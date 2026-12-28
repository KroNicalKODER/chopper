# Contributing

Thanks for helping. For anything bigger than a small fix, open an issue first so we agree on the idea before you write it.

1. Set Chopper up as in the [README](README.md) and make a branch.
2. Keep the change small and in the style of the code around it. The project rules are in [docs/rules](docs/rules).
3. There is no unit-test suite. Checks are scripts in `chopper/probes`; run the ones for the part you changed, for example
   `.\.venv\Scripts\python.exe probes\verify_record_replay.py`. Some open windows on your screen or a hidden desktop.
4. In the pull request, say what you changed, which checks you ran with their results, and what you did not test.

Never include real passwords, keys, names, addresses, screenshots of your own accounts, or anything from `data/`, `logs/` or `artifacts/`.

Do not weaken approvals, masking or the vault without an issue about it first. Report a security problem privately to the
maintainer, not in a public issue.

By sending a contribution you agree that it is under the project's [Apache License 2.0](LICENSE), which also allows its use in a commercial version.
