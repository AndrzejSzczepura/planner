# Roster

A configurable duty/chore scheduler. Solves a fair rotation with [Google
OR-Tools](https://developers.google.com/optimization) (CP-SAT); everything
about your household is set up through a browser dashboard. Once it's
running, the **Quick start** tab in the app covers how to use it.

## Setup

Needs Python 3.10+.

```
pip install -r requirements.txt
streamlit run app.py
```

Opens in your browser. A demo household is pre-loaded so every tab has
something in it - poke around, then replace it with your own.

## Tests

```
python test_core.py     # regression + smoke tests, no browser needed
```
