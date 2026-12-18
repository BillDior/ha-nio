# NIO for Home Assistant

This fork extends [genelee26/ha-nio](https://github.com/genelee26/ha-nio) and uses a pinned, read-only [NIO-Dash-iOS](https://github.com/kissggj123/NIO-Dash-iOS) submodule as a reference for telemetry semantics, algorithms and dashboard design.

See the [Chinese README](README.md) for current status, architecture, setup and development instructions, and [docs/PLAN.md](docs/PLAN.md) for the phased implementation and 27-capability acceptance matrix.

The current development work is on the `feature/ha-core-foundation` branch in the GitHub fork and has not been released. The fork's main branch still contains upstream code.

The architecture separates a standard-library-only Python core, the Home Assistant adapter and the Web dashboard. The iOS project is not a runtime dependency; all clients, including vivo phones running the official HA app, access Home Assistant rather than independently polling NIO.

The verified baseline supports fresh request signatures and full read-only RVS telemetry. Default polling remains 5 minutes while driving, 15 minutes during the day and 30 minutes at night. Native HA SMS reauthentication using the captured account profile has now been verified with a real code and a new token reading the same vehicle; automatic refresh-token renewal is still unverified. Recent journeys, persistent observed telemetry, filtered SOC consumption and an experimental standard-library ridge model are implemented; predictions require confirmed capacity and sufficient valid real samples.

Keep real credentials, private keys, captures and personal location history outside this repository. Attribution and licensing are in [LICENSE](LICENSE) and [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md).
