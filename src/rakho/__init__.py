"""Rakho: agent memory that inspects before it keeps."""

from rakho.embeddings import (
    Embedder,
    HashingEmbedder,
    HuggingFaceEmbedder,
    JinaEmbedder,
    auto_embedder,
)
from rakho.gate import AllowAllGate, DefaultPolicyGate, PolicyGate
from rakho.models import (
    AuditReport,
    Decision,
    ForgetReceipt,
    ForgetResult,
    GraphReport,
    KeepResult,
    Memory,
    Mutation,
    RecallResult,
    Refusal,
)
from rakho.store import Rakho

__all__ = [
    "AllowAllGate",
    "AuditReport",
    "Decision",
    "DefaultPolicyGate",
    "Embedder",
    "ForgetReceipt",
    "ForgetResult",
    "GraphReport",
    "HashingEmbedder",
    "HuggingFaceEmbedder",
    "JinaEmbedder",
    "KeepResult",
    "Memory",
    "Mutation",
    "PolicyGate",
    "Rakho",
    "RecallResult",
    "Refusal",
    "SluiceGate",
    "GatedStore",
    "GatedSkip",
    "auto_embedder",
]

__version__ = "0.3.0"


def __getattr__(name: str):
    if name == "SluiceGate":
        from rakho.sluice_gate import SluiceGate

        return SluiceGate
    if name in {
        "GatedStore",
        "GatedSkip",
        "ForgetUserResult",
        "generate_store",
        "generate_postgres_store",
    }:
        from rakho import gated_store

        return getattr(gated_store, name)
    raise AttributeError(f"module 'rakho' has no attribute {name!r}")
