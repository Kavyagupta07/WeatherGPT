const node = (id) => document.getElementById(id);
const form = node("chat-form");
const question = node("question");
const mode = node("mode");
const scenario = node("scenario");
const messages = node("messages");
const evidence = node("evidence");
let previous = null;
let busy = false;
let changingScenario = false;

async function request(path, body) {
  const response = await fetch(path, body ? {
    method: "POST",
    headers: {"Content-Type": "application/json"},
    body: JSON.stringify(body),
  } : {});
  if (!response.ok) throw new Error("WeatherGPT could not complete that request.");
  return response.json();
}

function item(tag, value, className) {
  const element = document.createElement(tag);
  element.textContent = value;
  if (className) element.className = className;
  return element;
}

function bubble(value, type = "bot") {
  const element = item("div", value, `message ${type}`);
  messages.append(element);
  messages.scrollTop = messages.scrollHeight;
  return element;
}

function clock(minutes) {
  return String(Math.floor(minutes / 60)).padStart(2, "0") + ":" + String(minutes % 60).padStart(2, "0");
}

function intervalLabel(scope) {
  const primary = clock(scope.start) + "–" + clock(scope.end);
  if (scope.alternate_start == null) return primary + " IST";
  const alternate = clock(scope.alternate_start) + "–" + clock(scope.alternate_start + 60);
  return primary + " and " + alternate + " IST";
}

function windowLabel(scope) {
  return scope.city + " · " + intervalLabel(scope);
}

function details(rows) {
  const list = document.createElement("dl");
  for (const [label, value] of rows) {
    const row = item("div", "", "metric");
    row.append(item("dt", label), item("dd", value));
    list.append(row);
  }
  return list;
}

function renderEvidence(data) {
  const {alerts, tools, route} = data;
  evidence.replaceChildren();
  if (data.mode === "live") {
    evidence.append(details([
      ["Resolved place", data.scope.city],
      ["Data source", data.forecast?.source || "Live warnings unavailable"],
      ["Valid interval", intervalLabel(data.scope)],
      data.forecast?.locations
        ? ["Sample locations", data.forecast.locations.length]
        : ["Hourly samples", data.forecast?.samples ?? "–"],
      ["Tool route", route === "openai" ? "LLM" : "Built-in parser"],
    ]));
    return;
  }
  if (!alerts?.source) {
    evidence.append(item("p", "Run a simulated alert query to inspect recovery evidence."));
    return;
  }
  const rows = [
    ["Scope", windowLabel(alerts.scope)],
    ["Checked cutoff", alerts.cutoff],
    ["Signature", alerts.signature_verified ? "Verified" : "Failed"],
    ["Manifest coverage", alerts.manifest_complete ? "Complete" : "Incomplete"],
    ["Positions requested", alerts.requested.join(", ") || "None"],
    ["Positions verified", alerts.recovered.join(", ") || "None"],
    ["Disjoint and skipped", alerts.skipped.join(", ") || "None"],
    ["Selective payload", `${alerts.payload_bytes} B`],
    ["Full replay payload", alerts.full_replay_payload_bytes === null ? "Unavailable" : `${alerts.full_replay_payload_bytes} B`],
    ["Signed manifest", `${alerts.manifest_bytes} B`],
    ["Release check", alerts.release_guard === "passed" ? "Passed" : "Withheld"],
    ["Tool route", route === "openai" ? "LLM" : "Built-in parser"],
    ["Executed tools", tools.join(", ")],
  ];
  evidence.append(details(rows));
}

function forecastSummary(forecast) {
  if (forecast.error) return forecast.error;
  const low = forecast.temperature_min;
  const high = forecast.temperature_max;
  const temperature = low === high ? low + " °C" : low + "–" + high + " °C";
  return temperature + " · up to " + forecast.rain_probability + "% rain probability";
}

function appendLocalForecast(block, forecast) {
  if (forecast.alternate) {
    for (const window of [forecast, forecast.alternate]) {
      block.append(item("p", clock(window.start) + " IST · " + forecastSummary(window)));
    }
  } else {
    block.append(item("p", forecastSummary(forecast)));
  }
}

function renderAnswer(data, prompt) {
  if (data.message) {
    evidence.replaceChildren(item("p", data.choices?.length ? "Choose a location to continue." : "No forecast returned for this request."));
    const block = bubble([data.message, data.route_note].filter(Boolean).join(" "));
    if (data.choices?.length) {
      const choices = item("div", "", "examples place-choices");
      for (const place of data.choices) {
        const option = item("button", place.label);
        option.type = "button";
        option.addEventListener("click", () => send(prompt, place));
        choices.append(option);
      }
      block.append(choices);
    }
    messages.scrollTop = messages.scrollHeight;
    return;
  }
  const block = bubble("");
  block.append(item("h3", windowLabel(data.scope)));
  if (data.alerts) {
    const labels = {
      verified_match: "Verified warning · simulation",
      verified_empty: "No matching alert · simulation",
      unverified: "Unverified",
    };
    block.append(item("div", labels[data.alerts.status], data.alerts.status === "unverified" ? "status problem" : "status"));
    block.append(item("p", data.alerts.reason));
    for (const alert of data.alerts.alerts || []) {
      block.append(item("p", `${alert.hazard} (${alert.id}), ${clock(alert.start)}–${clock(alert.end)} IST in the requested window.`));
    }
    if (data.alerts.checked_as_of) {
      block.append(item("p", `Simulated source cutoff ${data.alerts.cutoff} · ${data.alerts.checked_as_of}`));
    }
  }
  if (data.forecast) {
    const f = data.forecast;
    if (f.date) block.append(item("p", f.source + " · " + f.date));
    if (f.locations) {
      block.append(item("p", "Regional snapshot from the cities below. Weather can vary elsewhere in the state."));
      for (const location of f.locations) {
        block.append(item("h3", location.city));
        appendLocalForecast(block, location.forecast);
      }
    } else {
      appendLocalForecast(block, f);
    }
    if (f.current) {
      const current = f.current;
      const readings = [
        current.temperature_2m == null ? null : current.temperature_2m + " °C",
        current.relative_humidity_2m == null ? null : current.relative_humidity_2m + "% humidity",
        current.wind_speed_10m == null ? null : current.wind_speed_10m + " km/h wind",
      ].filter(Boolean);
      if (readings.length) {
        const time = current.time?.split("T")[1];
        const label = time ? "Current conditions at " + time + " IST" : "Current conditions";
        block.append(item("p", label + " · " + readings.join(" · ")));
      }
    }
  }
  if (data.route_note) block.append(item("p", data.route_note));
  previous = data.scope;
  renderEvidence(data);
  messages.scrollTop = messages.scrollHeight;
}

async function send(prompt, place) {
  if (busy || changingScenario || !prompt.trim()) return;
  busy = true;
  node("send").disabled = true;
  mode.disabled = true;
  scenario.disabled = true;
  messages.querySelectorAll(".place-choices").forEach((choices) => choices.remove());
  bubble(place?.label || prompt, "user");
  question.value = "";
  const progress = bubble("Checking the requested scope…");
  try {
    const data = await request("/api/chat", {message: prompt, mode: mode.value, previous, selected_place_id: place?.id});
    progress.remove();
    renderAnswer(data, prompt);
  } catch (error) {
    progress.textContent = error.message;
  } finally {
    busy = false;
    node("send").disabled = false;
    mode.disabled = false;
    scenario.disabled = changingScenario || mode.value === "live" || !scenario.options.length;
  }
}

function showState(data) {
  if (!scenario.options.length) {
    for (const [value, label] of Object.entries(data.scenarios)) {
      const option = item("option", label);
      option.value = value;
      scenario.append(option);
    }
  }
  scenario.value = data.scenario;
  node("cutoff").textContent = data.cutoff;
  node("missing").textContent = data.missing.join(", ") || "None";
}

form.addEventListener("submit", (event) => {
  event.preventDefault();
  send(question.value);
});
for (const id of ["live-examples", "replay-examples"]) {
  node(id).addEventListener("click", (event) => {
    if (event.target.dataset.prompt) send(event.target.dataset.prompt);
  });
}
mode.addEventListener("change", () => {
  const live = mode.value === "live";
  previous = null;
  node("live-examples").hidden = !live;
  node("replay-examples").hidden = live;
  node("replay-controls").hidden = live;
  node("evidence-title").textContent = live ? "Forecast details" : "Verification evidence";
  scenario.disabled = changingScenario || live || !scenario.options.length;
  node("mode-note").textContent = live
    ? "Forecasts from Open-Meteo. Official live warnings are unavailable."
    : "Scenario data only. This view does not show current weather warnings.";
  const guide = node("intro-message");
  guide.textContent = live
    ? "Enter a place in India or ask a question like “Will it rain in Kochi tomorrow?”"
    : "Ask for a simulated briefing in Mirzapur, Varanasi or Prayagraj.";
  messages.replaceChildren(guide);
  evidence.replaceChildren(item("p", live
    ? "Ask for a forecast to see the resolved location and data source."
    : "Run an alert query to inspect the signed manifest and recovery decision."));
});
scenario.addEventListener("change", async () => {
  changingScenario = true;
  scenario.disabled = true;
  node("send").disabled = true;
  try {
    showState(await request("/api/scenario", {name: scenario.value}));
    evidence.replaceChildren(item("p", "Feed scenario changed. Repeat the alert query to verify against this state."));
  } catch (error) {
    bubble(error.message);
    try {
      showState(await request("/api/state"));
    } catch {
      node("cutoff").textContent = "Unavailable";
      node("missing").textContent = "Unavailable";
    }
  } finally {
    changingScenario = false;
    node("send").disabled = busy;
    scenario.disabled = busy || mode.value === "live";
  }
});
request("/api/state").then((data) => {
  showState(data);
  scenario.disabled = busy || mode.value === "live";
  node("assistant").textContent = data.assistant === "openai" ? "LLM configured" : "Built-in parser";
}).catch((error) => {
  node("assistant").textContent = "Disconnected";
  bubble(error.message);
});
