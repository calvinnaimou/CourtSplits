import { useEffect, useRef, useState } from "react";
import { listSeasons } from "./api/client";

export const ALL_SEASONS = "all";

/**
 * The Season picker's state, shared by the search pages and the player
 * season page. Options come from GET /seasons; until the user picks one,
 * the selection follows the backend's default (the latest season), even
 * when the list is re-fetched later (refreshKey changes, e.g. after live
 * data comes back from an outage). A season the user picked, or one handed
 * in as `initial`, is never overridden.
 */
export function useSeasonChoice(refreshKey = 0, initial?: string) {
  const [options, setOptions] = useState<string[]>([]);
  const [season, setSeasonState] = useState<string | undefined>(initial);
  const chosen = useRef(initial !== undefined);

  useEffect(() => {
    listSeasons()
      .then((res) => {
        setOptions(res.seasons);
        if (!chosen.current) setSeasonState(res.default ?? undefined);
      })
      .catch(() => {});
  }, [refreshKey]);

  function setSeason(value: string) {
    chosen.current = true;
    setSeasonState(value);
  }

  return { options, season, setSeason };
}
