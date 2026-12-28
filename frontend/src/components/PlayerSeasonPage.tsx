import { useEffect, useState } from "react";
import { getPlayerSeason } from "../api/client";
import type { PlayerSeasonResult, SeasonType } from "../api/types";
import { STAT_FILTERS } from "../statFilters";
import { ALL_SEASONS, useSeasonChoice } from "../useSeasonChoice";
import ResultsTable from "./ResultsTable";
import SeasonField from "./SeasonField";

interface Props {
  playerName: string;
  // The Season picked on the search page this was opened from (undefined =
  // the latest season). The user can still change it here.
  initialSeason: string | undefined;
  onBack: () => void;
  onSelectGame: (gameId: number) => void;
}

const SEASON_OPTIONS: { label: string; value: SeasonType }[] = [
  { label: "Season", value: "regular" },
  { label: "Playoffs", value: "playoffs" },
  { label: "Both", value: "both" },
];

export default function PlayerSeasonPage({ playerName, initialSeason, onBack, onSelectGame }: Props) {
  const [seasonType, setSeasonType] = useState<SeasonType>("regular");
  const { options: seasonOptions, season, setSeason } = useSeasonChoice(0, initialSeason);
  const [result, setResult] = useState<PlayerSeasonResult | null>(null);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    setResult(null);
    setError(null);
    getPlayerSeason({ player_name: playerName, season_type: seasonType, season })
      .then(setResult)
      .catch((err) => setError(String(err)));
  }, [playerName, seasonType, season]);

  return (
    <div className="page">
      <button className="back-btn" onClick={onBack}>
        &larr; Back to search
      </button>
      <h1>{playerName}</h1>

      <div className="season-toggle">
        {SEASON_OPTIONS.map((opt) => (
          <button
            key={opt.value}
            className={seasonType === opt.value ? "active" : ""}
            onClick={() => setSeasonType(opt.value)}
          >
            {opt.label}
          </button>
        ))}
      </div>
      <div className="filters">
        <SeasonField id="player-season-season" options={seasonOptions} value={season} onChange={setSeason} />
      </div>

      {error && <p className="error-banner">{error}</p>}
      {!result && !error && <p>Loading...</p>}

      {result && (
        <>
          <p className="summary">
            {result.games_played === 0 && season && season !== ALL_SEASONS
              ? `No games in ${season}`
              : `${result.games_played} games played`}
          </p>
          <div className="averages-bar">
            {STAT_FILTERS.map((f) => (
              <div className="avg-cell" key={f.metric}>
                <div className="avg-label">{f.label}</div>
                <div className="avg-value">
                  {result.averages[f.metric as keyof typeof result.averages] ?? "-"}
                </div>
              </div>
            ))}
          </div>
          <ResultsTable games={result.games} onSelectGame={onSelectGame} showPlayerColumn={false} />
        </>
      )}
    </div>
  );
}
