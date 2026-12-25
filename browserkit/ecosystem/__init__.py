"""browserkit ecosystem package (v1.15).

Consolidated home for external-ecosystem concerns:

- ``common``   shared paths / atomic JSON / hashing / remote fetch / disclaimer
- ``sites``    declarative site adaptation rules, feeds sync, runtime application
- ``feedback`` local non-private signals -> proposals -> review -> export/import
- ``manager``  unified management over plugins / extensions / userscripts / site rules
- ``cli``      argparse/dispatch for ``bk manage`` / ``bk eco`` / ``bk site``

Existing plugin/extension/userscript engine remains in ``browserkit.plugins``;
the manager delegates to it instead of duplicating storage or logic.
"""
from . import common, feedback, manager, sites  # noqa: F401
from .common import DISCLAIMER, disclaimer, disclaimer_text  # noqa: F401

__all__ = ["common", "sites", "feedback", "manager", "DISCLAIMER", "disclaimer", "disclaimer_text"]