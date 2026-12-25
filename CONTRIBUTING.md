# Contributing to Google Flow Studio

Thanks for your interest in contributing!

## Development Setup

```bash
git clone https://github.com/11234201/google-flow-studio.git
cd google-flow-studio
python -m venv .venv
# Windows: .venv\Scripts\activate  |  macOS/Linux: source .venv/bin/activate
pip install -e ".[dev]"
pytest -v
```

## Guidelines

1. **Keep runtime storage self-contained**: Never hardcode drive letters or home directories; use `StudioConfig` paths and `subprocess_env()`.
2. **Respect platform auth & verification boundaries**: Never add CAPTCHA solving, anti-bot evasion, or credential bypass logic. Pause jobs cleanly with `SessionVerificationRequiredError` so the user can complete sign-in in their visible browser.
3. **Write tests**: Every bug fix or feature should include unit or real-FFmpeg regression tests in `tests/test_studio.py`.
4. **License**: All contributions are licensed under the project's [MIT + NO CLAUDE License (MITNC-1.0)](LICENSE).
