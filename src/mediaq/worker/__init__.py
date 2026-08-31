"""The worker pool: a supervisor process managing N independent, long-lived
child processes, each running its own claim -> process -> ack loop.
"""
