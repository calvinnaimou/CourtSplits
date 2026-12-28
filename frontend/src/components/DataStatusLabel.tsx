import { useEffect, useState } from "react";
import { getDataStatus } from "../api/client";
import type { DataStatus } from "../api/types";

const POLL_MS = 60_000;
const PAUSED_AFTER_MS = 36 * 60 * 60 * 1000; // design doc §2.9

interface Props {
  // Called once when live data becomes available again after being
  // unavailable, so the search pages can re-fetch their season lists.
  onLiveRecovered: () => void;
}

function formatDate(isoDate: string): string {
  const [y, m, d] = isoDate.split("-").map(Number);
  return new Date(y, m - 1, d).toLocaleDateString("en-US", { month: "short", day: "numeric", year: "numeric" });
}

export function labelText(status: DataStatus, now: number = Date.now()): string | null {
  if (!status.live_configured) return null;
  if (!status.live_available) {
    const shown = status.seasons.length ? status.seasons.join(", ") : "historical data";
    return `Current-season data unavailable \u2014 showing ${shown} only`;
  }
  if (!status.data_through) return null;
  let text = `Data through ${formatDate(status.data_through)}`;
  if (status.last_outcome === "blocked_data") {
    text += " \u00b7 update blocked";
  } else if (status.last_checked_at && now - Date.parse(status.last_checked_at) > PAUSED_AFTER_MS) {
    text += " \u00b7 updates paused";
  }
  return text;
}

/** Subtle "Data through <date>" line under the logo. Renders nothing until
 * live data is configured on the server, so the site looks unchanged
 * without it. While live data is unavailable it re-checks every minute
 * (only while the tab is visible) and stops once it's back. */
export default function DataStatusLabel({ onLiveRecovered }: Props) {
  const [status, setStatus] = useState<DataStatus | null>(null);

  useEffect(() => {
    getDataStatus().then(setStatus).catch(() => {});
  }, []);

  const waitingForLive = status !== null && status.live_configured && !status.live_available;

  useEffect(() => {
    if (!waitingForLive) return;
    const timer = window.setInterval(() => {
      if (document.visibilityState !== "visible") return;
      getDataStatus()
        .then((next) => {
          setStatus(next);
          if (next.live_available) onLiveRecovered();
        })
        .catch(() => {});
    }, POLL_MS);
    return () => window.clearInterval(timer);
  }, [waitingForLive, onLiveRecovered]);

  const text = status ? labelText(status) : null;
  if (!text) return null;
  return <p className="data-status">{text}</p>;
}
