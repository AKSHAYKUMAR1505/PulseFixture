# PulseFixture
Reproducible HTTP health gates for developers, plus an offline incident-dashboard demo.

**Preview 0.5.0rc2.** A small local-first Python toolkit that tests policy based on HTTP status and latency, produces predictable JSON and exit codes, and lets developers experiment safely with monitor/incident states. Not a production uptime service.

If PulseFixture helps you test or demonstrate reliability scenarios, consider starring the repo. Feedback and contributions are welcome.

## 16-second demo

![PulseFixture offline demo: CLI health gates pass and fail on synthetic fixtures, then the local dashboard records two simulated checks. No live website traffic.](docs/pulsefixture-demo.gif)

*Fixtures and dashboard checks are simulated, not measured website uptime.*

## Try the offline health gate
Requires Python 3.10+. Clone the repository and run these commands in a fresh virtual environment:
```sh
git clone https://github.com/AKSHAYKUMAR1505/PulseFixture.git
cd PulseFixture
python -m venv .venv
# Activate the virtual environment before installing.
python -m pip install .
pulsefixture --version
pulsefixture gate --fixture examples/healthy.json --max-latency-ms 250
pulsefixture gate --fixture examples/degraded.json --max-latency-ms 250
```
Exit codes: 0 passed, 1 policy failed, 2 invalid input/configuration. These are synthetic fixtures, not measured uptime.
For Windows, create a venv with python -m venv .venv and use .venv\Scripts\python.exe to install, and .venv\Scripts\pulsefixture.exe to run.

## Explore the dashboard
```sh
python -m pip install ".[dashboard]"
pulsefixture serve
```
Open http://127.0.0.1:8000/dashboard/ and add a synthetic URL such as https://example.com/. Run the manually triggered worker or check. Data is simulated: default 200/25ms, not real traffic. The local SQLite database is unauthenticated; do not expose the dashboard publicly.

To demonstrate an outage and recovery without network access, add a new monitor with the optional simulation sequence `down, down, up`. Run three simulated checks. The first creates one incident, the second remains down without creating another, and the third records one recovery. Subsequent checks stay up. A step represents a complete check: a simulated down step returns HTTP 503 for all retries; an up step returns HTTP 200. Each result uses synthetic 25ms latency.

The API accepts `simulation_sequence` in `POST /monitors`, for example `{"url":"https://example.com/outage","simulation_sequence":["down","down","up"]}`. Sequences contain 1–20 `up`/`down` values and use only the built-in offline transport. The sequence and next-step position are stored in SQLite and advance atomically with each check, so restarting the app or registering a duplicate URL neither resets nor changes the fixture. Existing/default monitors remain unchanged; use a new synthetic URL for a different scenario.

Optional live gate: strictly limited to a public HTTPS endpoint you own or have explicit permission to check. It performs one bounded HEAD request using a validated public IPv4 address, TLS hostname verification and no redirects. Never use it to probe arbitrary targets. No authorized live endpoint has yet been tested.

## First contribution
Start with the offline example and propose one focused issue or regression test. Small reproductions, careful tests and clear documentation are welcome. No live target probes in tests. Browse the [three open contributor tasks](https://github.com/AKSHAYKUMAR1505/PulseFixture/issues), starting with [version metadata consistency (good first issue)](https://github.com/AKSHAYKUMAR1505/PulseFixture/issues/1). Other open tasks cover [monitor lifecycle](https://github.com/AKSHAYKUMAR1505/PulseFixture/issues/3) and [paged history and bounded storage](https://github.com/AKSHAYKUMAR1505/PulseFixture/issues/5). Configurable simulation and atomic scheduling are now implemented.

## Contributing
See CONTRIBUTING.md. Practical opportunities include version metadata, monitor lifecycle and history pagination. Run python -m pip install ".[test]" followed by python -m unittest discover -s tests -v. Frontend changes need npm ci and npm run build in dashboard/ and synchronized packaged assets.

## Status and limitations
50 tests and installed-wheel CLI/dashboard smoke checks passed on Linux, including deterministic outage and recovery. All four jobs in the [latest hosted CI matrix](https://github.com/AKSHAYKUMAR1505/PulseFixture/actions/runs/52976170633) passed on Linux and Windows with Python 3.10 and 3.12. Earlier Chromium desktop/mobile smoke checks passed; the new fixture browser smoke check has not yet been run. No background monitoring, authentication, hosted deployment or live alerting is provided.
Original PulseFixture code is MIT licensed by C Akshay Kumar (2026); third-party components retain their own licenses. See LICENSE and THIRD_PARTY_NOTICES.md. This is an early public release candidate, not a production-ready service. AI tools assisted development and verification; maintainers and contributors should review and understand their changes.


The package, command and Python import are now all named `pulsefixture`. Prior private versions used another name; an existing database is not migrated automatically. Use the explicit `--db` option before the subcommand to open a previously created database if needed; make a backup first.
