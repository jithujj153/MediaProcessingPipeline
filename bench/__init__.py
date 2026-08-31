"""Load-testing harness for the running API (see `make bench` / `bench/load.py`).

Talks to a live `mediaq` deployment over HTTP exactly like any other
client would — no shortcuts through internal Python APIs — so the
numbers it produces reflect what a real caller experiences, including
network/serialization overhead the queue's own unit tests never see.
"""
