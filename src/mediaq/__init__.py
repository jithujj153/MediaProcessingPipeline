"""mediaq: a from-scratch priority job queue for media processing.

Package layout mirrors the build order documented in docs/LEARNING_PATH.md:
queue/ (core reliability primitives) -> db/ + storage/ (persistence) ->
processing/ (domain logic) -> worker/ (execution) -> services/ (housekeeping)
-> api/ (HTTP surface).
"""

__version__ = "0.1.0"
