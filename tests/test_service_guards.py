import ast
import unittest
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace

from nio_core.models import sample_datetime

path = Path(__file__).resolve().parents[1]/"custom_components/nio/services.py"
class FakeNioApiError(Exception):
    pass

tree=ast.parse(path.read_text(encoding="utf-8"))
outer=next(node for node in tree.body if isinstance(node,ast.FunctionDef) and node.name=="async_register_services")
control=next(node for node in outer.body if isinstance(node,ast.AsyncFunctionDef) and node.name=="_control")
module=ast.parse("from __future__ import annotations")
module.body.append(control)
ns={"hass":None,"ServiceValidationError":ValueError,"sample_datetime":sample_datetime,"READ_ONLY_MODE":False,
    "CONTROL_ACTIONS_ENABLED":frozenset({"lock","unlock","unlock_start","findme","climate_on","climate_off"}),
    "NioApiError":FakeNioApiError,"VEHICLE_STATE_PARKED":2,
    "_schedule_control_confirmation":lambda h,r,a:None,
    "dt_util":SimpleNamespace(utcnow=lambda:datetime.fromtimestamp(1800000000,timezone.utc))}
exec(compile(ast.fix_missing_locations(module),str(path),"exec"),ns)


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


if __name__=="__main__":unittest.main()
