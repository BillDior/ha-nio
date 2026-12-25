import ast
import unittest
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace

from nio_core.models import sample_datetime

path = Path(__file__).resolve().parents[1]/"custom_components/nio/services.py"
button_path = Path(__file__).resolve().parents[1]/"custom_components/nio/button.py"
class FakeNioApiError(Exception):
    pass

class FakeUnauthorized(Exception):
    def __init__(self, context=None, user_id=None, entity_id=None, permission=None):
        super().__init__("Unauthorized")
        self.context=context
        self.user_id=user_id
        self.entity_id=entity_id
        self.permission=permission

SERVICE_HANDLERS=("_get_history","_checkin","_control","_get_virtual_keys",
                  "_get_maintenance","_get_service_orders","_inject_debug_order",
                  "_clear_debug_orders")

tree=ast.parse(path.read_text(encoding="utf-8"))
outer=next(node for node in tree.body if isinstance(node,ast.FunctionDef) and node.name=="async_register_services")
module=ast.parse("from __future__ import annotations")
for helper_name in ("_ensure_admin_context","_ensure_admin"):
    module.body.append(next(node for node in tree.body if isinstance(node,ast.AsyncFunctionDef) and node.name==helper_name))
for handler_name in SERVICE_HANDLERS:
    module.body.append(next(node for node in outer.body if isinstance(node,ast.AsyncFunctionDef) and node.name==handler_name))
ns={"hass":None,"ServiceValidationError":ValueError,"Unauthorized":FakeUnauthorized,
    "sample_datetime":sample_datetime,"READ_ONLY_MODE":False,"CHECKIN_ENABLED":True,
    "CONTROL_ACTIONS_ENABLED":frozenset({"lock","unlock","unlock_start","findme","climate_on","climate_off"}),
    "NioApiError":FakeNioApiError,"VEHICLE_STATE_PARKED":2,"DEBUG_SAMPLES":{},
    "_schedule_control_confirmation":lambda h,r,a:None,
    "dt_util":SimpleNamespace(utcnow=lambda:datetime.fromtimestamp(1800000000,timezone.utc))}
exec(compile(ast.fix_missing_locations(module),str(path),"exec"),ns)

button_tree=ast.parse(button_path.read_text(encoding="utf-8"))
button_mod=ast.parse("from __future__ import annotations")
for cls_name in ("NioRefreshButton","NioOrdersRefreshButton"):
    button_mod.body.append(next(node for node in button_tree.body if isinstance(node,ast.ClassDef) and node.name==cls_name))
button_ns={"NioEntity":type("NioEntity",(),{}),"NioOrdersEntity":type("NioOrdersEntity",(),{}),
           "ButtonEntity":type("ButtonEntity",(),{}),
           "_ensure_admin_context":ns["_ensure_admin_context"],
           "_debug_diagnostics_notice":lambda c:None}
exec(compile(ast.fix_missing_locations(button_mod),str(button_path),"exec"),button_ns)

def _fake_hass(users):
    async def async_get_user(user_id):
        return users.get(user_id)
    return SimpleNamespace(auth=SimpleNamespace(async_get_user=async_get_user))


class ServiceGuardTests(unittest.IsolatedAsyncioTestCase):
    async def test_unverified_action_blocks_before_lookup(self):
        touched=[]
        ns["CONTROL_ACTIONS_ENABLED"]=frozenset({"lock"})
        ns["_runtime_for_device"]=lambda h,d:touched.append("runtime")
        try:
            call=SimpleNamespace(data={"action":"unlock","confirm":True,"pin":"123456"})
            with self.assertRaisesRegex(ValueError,"not enabled"):
                await ns["_control"](call)
            self.assertEqual(touched,[])
        finally:
            ns["CONTROL_ACTIONS_ENABLED"]=frozenset({"lock","unlock","unlock_start","findme","climate_on","climate_off"})

    async def test_read_only_blocks_before_lookup_or_network(self):
        touched=[]
        ns["READ_ONLY_MODE"]=True
        ns["_runtime_for_device"]=lambda h,d:touched.append("runtime")
        try:
            call=SimpleNamespace(data={"action":"lock","confirm":True})
            with self.assertRaisesRegex(ValueError,"read-only"):
                await ns["_control"](call)
            self.assertEqual(touched,[])
        finally:
            ns["READ_ONLY_MODE"]=False

    async def test_all_guards_before_network(self):
        calls=[]
        async def send(action,temperature,pin=None):
            calls.append(action)
            return {"status":"accepted"}
        entry=SimpleNamespace(options={"controls_enabled":False})
        status=SimpleNamespace(config_entry=entry,last_update_success=True,
            data={"exterior_status":{"vehicle_state":2,"sample_time":1800000000000}},
            client=SimpleNamespace(async_send_control=send))
        ns["_runtime_for_device"]=lambda h,d:SimpleNamespace(status=status)
        call=SimpleNamespace(data={"action":"lock","confirm":True})
        with self.assertRaises(ValueError):await ns["_control"](call)
        entry.options["controls_enabled"]=True
        call.data["confirm"]=False
        with self.assertRaises(ValueError):await ns["_control"](call)
        call.data["confirm"]=True
        status.last_update_success=False
        with self.assertRaises(ValueError):await ns["_control"](call)
        status.last_update_success=True
        # Freshness is no longer required for parked-car commands; the
        # stationary-state check is the safety gate. Use a stale sample throughout.
        status.data["exterior_status"]["sample_time"]=1799900000000
        call.data["action"]="climate_on"
        status.data["exterior_status"]["vehicle_state"]=3
        with self.assertRaises(ValueError):await ns["_control"](call)  # resting not parked
        status.data["exterior_status"]["vehicle_state"]=2
        self.assertEqual((await ns["_control"](call))["status"],"accepted")  # stale but parked
        self.assertEqual(calls,["climate_on"])
        call.data["action"]="lock"
        status.data["exterior_status"]["vehicle_state"]=1
        with self.assertRaises(ValueError):await ns["_control"](call)  # driving rejected
        self.assertEqual(calls,["climate_on"])
        status.data["exterior_status"]["vehicle_state"]=2
        self.assertEqual((await ns["_control"](call))["status"],"accepted")
        status.data["exterior_status"]["vehicle_state"]=3
        with self.assertRaises(ValueError):await ns["_control"](call)  # lock requires parked
        self.assertEqual(calls,["climate_on","lock"])
        call.data["action"]="unlock"
        with self.assertRaises(ValueError):await ns["_control"](call)  # unlock requires PIN
        call.data["pin"]="123456"
        status.data["exterior_status"]["vehicle_state"]=3
        with self.assertRaises(ValueError):await ns["_control"](call)  # resting is not parked
        status.data["exterior_status"]["vehicle_state"]=2
        self.assertEqual((await ns["_control"](call))["status"],"accepted")  # unlock mirrors lock
        self.assertEqual(calls,["climate_on","lock","unlock"])
        status.data["exterior_status"]["vehicle_state"]=None
        with self.assertRaises(ValueError):await ns["_control"](call)

    async def test_api_error_is_wrapped_as_validation_error(self):
        async def send(action,temperature,pin=None):
            raise FakeNioApiError("Command rejected (HTTP 200, result_code=not_parked)")
        entry=SimpleNamespace(options={"controls_enabled":True})
        status=SimpleNamespace(config_entry=entry,last_update_success=True,
            data={"exterior_status":{"vehicle_state":2}},
            client=SimpleNamespace(async_send_control=send))
        ns["_runtime_for_device"]=lambda h,d:SimpleNamespace(status=status)
        call=SimpleNamespace(data={"action":"lock","confirm":True})
        with self.assertRaisesRegex(ValueError,"not_parked"):
            await ns["_control"](call)

    async def test_unlock_start_requires_pin_and_parked(self):
        calls=[]
        async def send(action,temperature,pin=None):
            calls.append((action,pin))
            return {"status":"accepted"}
        entry=SimpleNamespace(options={"controls_enabled":True})
        status=SimpleNamespace(config_entry=entry,last_update_success=True,
            data={"exterior_status":{"vehicle_state":2}},
            client=SimpleNamespace(async_send_control=send))
        ns["_runtime_for_device"]=lambda h,d:SimpleNamespace(status=status)
        call=SimpleNamespace(data={"action":"unlock_start","confirm":True})
        with self.assertRaises(ValueError):
            await ns["_control"](call)
        call.data["pin"]="123456"
        status.data["exterior_status"]["vehicle_state"]=3
        with self.assertRaises(ValueError):
            await ns["_control"](call)
        status.data["exterior_status"]["vehicle_state"]=2
        self.assertEqual((await ns["_control"](call))["status"],"accepted")
        self.assertEqual(calls,[("unlock_start","123456")])

    async def test_non_admin_blocked_across_all_services_before_lookup(self):
        touched=[]
        ns["hass"]=_fake_hass({"guest":SimpleNamespace(is_admin=False)})
        ns["_runtime_for_device"]=lambda h,d:touched.append("runtime")
        payloads={
            "_control":{"action":"lock","confirm":True},
            "_get_service_orders":{"include_cancelled":True},
        }
        try:
            for name in SERVICE_HANDLERS:
                call=SimpleNamespace(data=payloads.get(name,{}),context=SimpleNamespace(user_id="guest"))
                with self.assertRaises(FakeUnauthorized,msg=name) as cm:
                    await ns[name](call)
                self.assertEqual(cm.exception.user_id,"guest")
                self.assertEqual(cm.exception.permission,"admin")
            self.assertEqual(touched,[])
        finally:
            ns["hass"]=None

    async def test_unknown_user_and_missing_auth_fail_closed(self):
        ns["hass"]=_fake_hass({})
        try:
            with self.assertRaises(FakeUnauthorized):
                await ns["_ensure_admin"](ns["hass"],SimpleNamespace(context=SimpleNamespace(user_id="deleted")))
            with self.assertRaises(FakeUnauthorized):
                await ns["_ensure_admin"](None,SimpleNamespace(context=SimpleNamespace(user_id="guest")))
        finally:
            ns["hass"]=None

    async def test_admin_and_system_context_allowed(self):
        hass=_fake_hass({"admin":SimpleNamespace(is_admin=True)})
        await ns["_ensure_admin"](hass,SimpleNamespace(context=SimpleNamespace(user_id="admin")))
        await ns["_ensure_admin"](hass,SimpleNamespace(context=SimpleNamespace(user_id=None)))
        await ns["_ensure_admin"](None,SimpleNamespace(context=None))

    async def test_refresh_buttons_require_admin_context(self):
        for cls_name in ("NioRefreshButton","NioOrdersRefreshButton"):
            refreshed=[]
            async def refresh():
                refreshed.append("refresh")
            btn=object.__new__(button_ns[cls_name])
            btn.hass=_fake_hass({"guest":SimpleNamespace(is_admin=False),
                                 "admin":SimpleNamespace(is_admin=True)})
            btn.entity_id=f"button.nio_{cls_name.lower()}"
            btn.coordinator=SimpleNamespace(async_request_refresh=refresh)

            btn._context=SimpleNamespace(user_id="guest")
            with self.assertRaises(FakeUnauthorized) as cm:
                await btn.async_press()
            self.assertEqual(cm.exception.entity_id,btn.entity_id)
            self.assertEqual(refreshed,[])

            btn._context=SimpleNamespace(user_id="admin")
            await btn.async_press()
            btn._context=SimpleNamespace(user_id=None)
            await btn.async_press()
            self.assertEqual(refreshed,["refresh","refresh"])


if __name__=="__main__":unittest.main()
