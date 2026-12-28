"""ESPN team ID -> BigDataBall TEAMS-sheet short name, for all 30 teams.

Mapped by ID only: ESPN's names don't match BigDataBall's spellings
(e.g. "Portland Trail Blazers"), and abbreviations can be null. IDs and
display names come from the step-1 probe run (design doc §4.13);
tests/pipeline/test_espn_teams.py checks this covers exactly the 30 short
names in data/processed/teams.parquet.
"""

ESPN_TEAM_IDS = {
    "1": "Atlanta",          # Atlanta Hawks
    "2": "Boston",           # Boston Celtics
    "17": "Brooklyn",        # Brooklyn Nets
    "30": "Charlotte",       # Charlotte Hornets
    "4": "Chicago",          # Chicago Bulls
    "5": "Cleveland",        # Cleveland Cavaliers
    "6": "Dallas",           # Dallas Mavericks
    "7": "Denver",           # Denver Nuggets
    "8": "Detroit",          # Detroit Pistons
    "9": "Golden State",     # Golden State Warriors
    "10": "Houston",         # Houston Rockets
    "11": "Indiana",         # Indiana Pacers
    "12": "LA Clippers",     # LA Clippers
    "13": "LA Lakers",       # Los Angeles Lakers
    "29": "Memphis",         # Memphis Grizzlies
    "14": "Miami",           # Miami Heat
    "15": "Milwaukee",       # Milwaukee Bucks
    "16": "Minnesota",       # Minnesota Timberwolves
    "3": "New Orleans",      # New Orleans Pelicans
    "18": "New York",        # New York Knicks
    "25": "Oklahoma City",   # Oklahoma City Thunder
    "19": "Orlando",         # Orlando Magic
    "20": "Philadelphia",    # Philadelphia 76ers
    "21": "Phoenix",         # Phoenix Suns
    "22": "Portland",        # Portland Trail Blazers
    "23": "Sacramento",      # Sacramento Kings
    "24": "San Antonio",     # San Antonio Spurs
    "28": "Toronto",         # Toronto Raptors
    "26": "Utah",            # Utah Jazz
    "27": "Washington",      # Washington Wizards
}
