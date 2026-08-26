"""Housekeeping background loops: the delayed-jobs poller, the reaper, and
(from Phase 3) the reconciler. None of these sit on the hot request path —
they exist purely to keep the queue's promises (retries happen, crashed
workers' jobs get recovered, uncertain writes get resolved) true over time.
"""
