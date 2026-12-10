import os

# No test reaches a real `codex`: the shared quota guard would otherwise ask the
# logged-in Codex CLI for a live reading (codex app-server). Tests that need the
# guard's verdict give it session records or mock `quota.check`.
os.environ["CODEX_QUOTA_LIVE"] = "0"
