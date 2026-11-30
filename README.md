# WeatherGPT

**CSE473 · Large Language Model and Agentic AI**

WeatherGPT answers scoped weather questions and demonstrates the patent disclosure's missing-alert recovery mechanism. The conversational agent chooses a validated tool and resolves location and time. The backend determines which messages it can skip, which it must recover and what alert status it can release.

## Run locally

Use Python 3.10 or newer. Extract the ZIP, open a terminal in the `WeatherGPT` folder and create a virtual environment.

**Windows PowerShell**

```powershell
py -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe -m uvicorn app:app --host 127.0.0.1 --port 8000
```

**macOS or Linux**

```sh
python3 -m venv .venv
.venv/bin/python -m pip install -r requirements.txt
.venv/bin/python -m uvicorn app:app --host 127.0.0.1 --port 8000
```

Open <http://127.0.0.1:8000>. The app opens in **Live forecast** mode. Location lookup and forecasts need an internet connection. **Simulated replay** works offline on a fixed fixture date. Run a single server process because the replay scenario state is stored in memory.

## Enable LLM tool calling

Copy `.env.example` to `.env`, set `OPENAI_API_KEY` and restart the server. The key stays on the server. You can set `OPENAI_MODEL` to a model your account supports that can call tools. The API receives the text of the query and any previous confirmed scope. The UI marks whether the route used the LLM or the built-in parser.

The model issues the structured `weather_request` tool call. FastAPI validates the arguments and runs `get_forecast`, `check_alerts`, or both. Follow-up questions carry the last confirmed scope. The response displays the resulting forecasts and statuses directly from the tools. The local parser supports the displayed example prompts and basic English/Hinglish time expressions.

## Classroom demonstration

1. Switch **Data source** to **Simulated replay** and set **Feed scenario** to **Two alert payloads missing**.
2. Click **Mirzapur**. The alert tool requests position **101** and skips **102**. It displays a simulated thunderstorm for the portion of the query that overlaps the alert.
3. Click **Varanasi**. The same feed has two missing payloads, both outside Varanasi's requested scope. The result is **No matching alert · simulation**, and zero payloads are fetched.
4. Select **Warning moves to Varanasi** and click **Any warnings now?**. The update's old and new coverage lets the same update remove the Mirzapur warning and add it in Varanasi.
5. Select **Manifest entry is missing** and repeat the query. The system returns **Unverified** because the missing impact cannot be bounded.

Try **Recovered payload fails digest verification** for Mirzapur, or **Warning is cancelled** for Varanasi. Each example query uses 08:00–10:00 IST on the fixed replay date. In **Live forecast**, enter an Indian place or state and a weather question, such as `Gangtok`, `Bengaluru tomorrow` or `Rampur, Uttar Pradesh`. Place lookup is limited to India. If several places match, select the correct state or district in the chat. If a small locality is absent from the location index, try a nearby town. Queries such as **kl ka wealter in UP** show a regional snapshot from representative cities. **Aaj 9 bje ka weather in Rajasthan** shows both 09:00 and 21:00 IST. Add AM/PM or a daypart to select one. Hourly readings use the start of the requested hour. Live mode uses Open-Meteo for forecasts and current model conditions. Official live warning status remains unverified.

## How the replay works

```mermaid
flowchart TD
    A["Chat request"] --> B["Validated tool call"]
    B --> C["Forecast tool"]
    B --> D["Resolve alert scope"]
    D --> E["Verify checkpoint and signed manifest"]
    E --> F{"Relevant payload missing?"}
    F -->|Yes| G["Fetch and verify relevant positions"]
    F -->|No| H["Evaluate scoped alert state"]
    G --> H
    E -->|Evidence missing| J["Unverified status"]
    H --> I["Recheck scope before release"]
```

- The simulated issuer starts at a signed checkpoint. A separately held manifest uses Ed25519 signatures and includes the prior and replacement coverage and a SHA-256 digest for each update.
- The receiver checks manifest continuity, filters by exact district and half-open time overlap, and verifies relevant payloads before applying them in sequence. The fixture shows insertions, a move and a cancellation.
- The release check snapshots the in-memory state and compares relevant evidence again under a lock. A changed scope causes reevaluation. The UI exposes recovery positions and selective versus full-replay payload bytes.
- The byte comparison excludes transport overhead. The signed manifest size is displayed separately. The fixtures test recoverable behavior in a controlled source and a single process. A production feed would need independently served manifests/replay, trustworthy cutoffs, authenticated providers and durable transactions. No official warning integration or city-wide bandwidth claim is made.

## Tests and entry points

From the project folder, run the command with the Python interpreter from the virtual environment.

```sh
python -m unittest discover -s tests -v
```

`app.py` defines the FastAPI routes, LLM adapter and forecast tool. `places.py` resolves Indian locations. `replay.py` contains the signed alerts and recovery logic. `static/` is the browser UI. Open <http://127.0.0.1:8000/docs> for the API.

References: [OpenAI function calling](https://developers.openai.com/api/docs/guides/function-calling) · [Open-Meteo forecast API](https://open-meteo.com/en/docs) · [Open-Meteo geocoding API](https://open-meteo.com/en/docs/geocoding-api)
