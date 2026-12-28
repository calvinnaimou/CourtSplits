"""Live-season refresh pipeline (docs/design/live-season-refresh.md).

Fetches BigDataBall's daily workbooks from Google Drive, validates them
(internally and against ESPN's public scoreboard), and loads them into
Postgres -- or keeps the last validated data and reports why.

Every module here is pure or takes the outside world (Drive, ESPN, GitHub,
the database, the clock) as an argument, so it can be tested without any
network access or database. Google libraries are imported only inside the
functions that talk to Drive.
"""
