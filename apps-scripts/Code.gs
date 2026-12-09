// Futures Board: Google Apps Script timer for the "Update futures" GitHub workflow.
// Paste this whole file into your Apps Script project (script.google.com), save it, set the GITHUB_TOKEN
// script property (the same one your other boards use), and attach a time-driven trigger (every 15 minutes) to triggerFutures.
// See README, "Timing (Google Apps Script)".

const FUTURES_REPO = "mzaiger/Futures";   // your GitHub repo: owner/repo

// Your 15-minute trigger runs this one. Kalshi and Polymarket never close, so it sends the event on EVERY tick, day and night.
function triggerFutures() {
  sendFuturesDispatch_({ event_type: "trigger-futures-pull" });
}

// Optional: run this by hand once to test it.
function testFutures() {
  sendFuturesDispatch_({ event_type: "trigger-futures-pull" });
}

function sendFuturesDispatch_(body) {
  const token = PropertiesService.getScriptProperties().getProperty("GITHUB_TOKEN");
  const res = UrlFetchApp.fetch("https://api.github.com/repos/" + FUTURES_REPO + "/dispatches", {
    method: "POST",
    headers: {
      "Authorization": "Bearer " + token,
      "Accept": "application/vnd.github.v3+json",
      "User-Agent": "Google-Apps-Script-Automation"
    },
    contentType: "application/json",
    payload: JSON.stringify(body),
    muteHttpExceptions: true
  });
  const code = res.getResponseCode();
  Logger.log(code === 204 ? "Futures workflow dispatched." : "Dispatch failed, HTTP " + code + ": " + res.getContentText());   // 401/403 = token, 404 = repo name or token access
}
