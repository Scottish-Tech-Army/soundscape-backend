# Unit tests

These are unit tests for the Python code in `src/`, for people changing that code. They need no Azure access or database. So far they cover only parts of `src/usagemetrics`.

Run them from the root of the repository, with Python 3.14 or later:

~~~bash
python3 -m venv .venv
.venv/bin/pip install -r src/usagemetrics/requirements.txt pytest
.venv/bin/python -m pytest tests
~~~
