"""Persistence: SQLAlchemy models, the per-process engine factory, and a
repository layer that only ever moves a job's status forward via
conditional UPDATEs — never a blind overwrite.
"""
