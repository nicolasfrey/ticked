# Coche

A native Linux client for **Microsoft To Do** (GTK4 / libadwaita), with desktop reminders, quick entry,
steps, recurrence and My Day. Work in progress — currently at the feasibility stage.

Coche is not affiliated with or endorsed by Microsoft.

## Status

Feasibility probe (`coche-probe`): sign in with a personal Microsoft account and read/write tasks through
Microsoft Graph.

```bash
docker build -f docker/Dockerfile.test -t coche-test .
docker run --rm -v "$PWD":/app coche-test pytest -q
```

## License

GPL-3.0-or-later. See [LICENSE](LICENSE).
