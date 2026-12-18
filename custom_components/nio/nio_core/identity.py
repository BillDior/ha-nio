from dataclasses import dataclass, field
from urllib.parse import parse_qsl


@dataclass(frozen=True, slots=True)
class ClientIdentity:
    app_id: str | None
    app_ver: str | None
    device_id: str = field(repr=False)
    user_agent: str = field(repr=False)
    user_guid: str = field(default="", repr=False)

    @classmethod
    def from_query(
        cls, query: str, *, user_agent: str, user_guid: str = ""
    ) -> "ClientIdentity":
        params = dict(parse_qsl(query, keep_blank_values=True))
        return cls(
            app_id=params.get("app_id"),
            app_ver=params.get("app_ver"),
            device_id=params.get("device_id", ""),
            user_agent=user_agent,
            user_guid=user_guid.strip(),
        )

    def request_headers(self, authorization: str) -> dict[str, str]:
        headers = {"Authorization": authorization}
        if self.user_agent:
            headers["User-Agent"] = self.user_agent
        guid = self.user_guid or self.device_id
        if guid:
            headers["User-Guid"] = guid
        return headers
