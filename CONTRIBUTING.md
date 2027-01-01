# Contributing

Bug reports, documentation fixes and pull requests are welcome. For a larger
change, open an issue first to discuss the approach.

## Development

TinyStack Fleet targets Linux and Python 3.11 or newer. On Windows, use WSL2 or a
Linux container.

```sh
python3 -m venv .venv
. .venv/bin/activate
pip install -e . ruff

python -m unittest discover -s tests -v
ruff check .
```

Unit tests mock Docker and should stay fast. CI runs only unit tests and Ruff, on
Python 3.11, 3.12 and 3.13.

Tests that need the full pinned upstream template must use files from the full
checkout, not a partial copy. To run the live restore drill on a disposable app,
follow [docs/demo.md](docs/demo.md). Clean up the test projects afterwards with
`tinystack-fleet down <fleet> --volumes --forget`.

## Pull requests

- Keep each pull request focused and add tests for changed behaviour.
- Update CHANGELOG.md and the relevant documentation.
- Do not commit generated fleets, `.env` files, backups or real user data.
- Use fictional data in tests and examples.
- Report security problems privately, as described in [SECURITY.md](SECURITY.md).

By contributing, you agree that your contributions are licensed under the MIT
license of this project.
