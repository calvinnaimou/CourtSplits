import { useCallback, useState } from "react";
import "./App.css";
import DataStatusLabel from "./components/DataStatusLabel";
import GameDetailModal from "./components/GameDetailModal";
import PlayerSearchPage from "./components/PlayerSearchPage";
import PlayerSeasonPage from "./components/PlayerSeasonPage";
import TeamSearchPage from "./components/TeamSearchPage";

type View =
  | { type: "playerSearch" }
  | { type: "teamSearch" }
  | { type: "playerSeason"; playerName: string; season: string | undefined };

function App() {
  const [view, setView] = useState<View>({ type: "playerSearch" });
  const [selectedGameId, setSelectedGameId] = useState<number | null>(null);
  // Bumped when live data comes back after an outage: the search pages then
  // re-fetch /seasons (and move to the new default if the user hadn't
  // picked a season).
  const [seasonsRefreshKey, setSeasonsRefreshKey] = useState(0);
  const onLiveRecovered = useCallback(() => setSeasonsRefreshKey((k) => k + 1), []);

  const showTabs = view.type === "playerSearch" || view.type === "teamSearch";

  return (
    <>
      <img src="/courtsplitslogo.png" alt="courtSplitz" className="app-logo" />
      <DataStatusLabel onLiveRecovered={onLiveRecovered} />
      {showTabs && (
        <div className="season-toggle" style={{ padding: "16px 24px 0" }}>
          <button
            className={view.type === "playerSearch" ? "active" : ""}
            onClick={() => setView({ type: "playerSearch" })}
          >
            Player
          </button>
          <button
            className={view.type === "teamSearch" ? "active" : ""}
            onClick={() => setView({ type: "teamSearch" })}
          >
            Team
          </button>
        </div>
      )}
      {view.type === "playerSearch" && (
        <PlayerSearchPage
          onSelectPlayer={(playerName, season) => setView({ type: "playerSeason", playerName, season })}
          onSelectGame={setSelectedGameId}
          seasonsRefreshKey={seasonsRefreshKey}
        />
      )}
      {view.type === "teamSearch" && (
        <TeamSearchPage onSelectGame={setSelectedGameId} seasonsRefreshKey={seasonsRefreshKey} />
      )}
      {view.type === "playerSeason" && (
        <PlayerSeasonPage
          playerName={view.playerName}
          initialSeason={view.season}
          onBack={() => setView({ type: "playerSearch" })}
          onSelectGame={setSelectedGameId}
        />
      )}
      {selectedGameId !== null && (
        <GameDetailModal gameId={selectedGameId} onClose={() => setSelectedGameId(null)} />
      )}
    </>
  );
}

export default App;
