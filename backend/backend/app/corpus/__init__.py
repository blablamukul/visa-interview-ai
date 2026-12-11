"""Superadmin inspection and curation surface for the M3.5 corpus."""

from .admin_api import create_corpus_admin_router, router

__all__ = ["create_corpus_admin_router", "router"]
