#!/bin/sh
# Launcher for the preview dev server (created for the Codebuff preview).
# Kept as a file because launchctl jobs start outside the project directory.
# Redirects its own output so it works without a wrapping shell.
cd /Users/arnavgrover60_/Desktop/Finacia_budget_planner || exit 1
exec python3 -c 'from app import app
app.run(port=5001)'
