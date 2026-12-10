import os

# No test ever counts or sweeps the real side-session notes folder of the
# host; tests that want one pass --notes-dir or set this to their own folder.
os.environ["WORKSPACE_GC_NOTES_DIR"] = os.path.join(os.sep, "nonexistent", "workspace-gc-test-notes")
