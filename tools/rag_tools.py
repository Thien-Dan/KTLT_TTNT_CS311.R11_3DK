"""Compatibility adapters exposing the RAG module to ReAct and LangGraph."""

from typing import Any

from rag.catalog import DEFAULT_CATALOG
from rag.retriever import KnowledgeRetrieverTool

__all__ = ["DEFAULT_CATALOG", "KnowledgeRetrieverTool", "knowledge_retriever", "register_rag_tool"]


def knowledge_retriever(query: str, top_k: int = 5, category: str | None = None,
                        severity: str | None = None, standard: str | None = None,
                        file_paths: list[str] | None = None) -> list[dict[str, Any]]:
    """ToolDispatcher-compatible retrieval function."""
    return KnowledgeRetrieverTool().search(
        query, top_k=top_k, category=category, severity=severity, standard=standard, file_paths=file_paths)


def register_rag_tool(dispatcher: Any, retriever: KnowledgeRetrieverTool | None = None) -> None:
    """Expose the retriever to the existing ReAct ToolDispatcher."""
    engine = retriever or KnowledgeRetrieverTool()

    def search_standards(query: str, top_k: int = 5, category: str | None = None,
                         standard: str | None = None, file_paths: list[str] | None = None) -> list[dict[str, Any]]:
        return engine.current().search(query, top_k=top_k, category=category, standard=standard, file_paths=file_paths)

    dispatcher.register(name="knowledge_retriever", func=search_standards,
                        description="Search verified standards, team conventions, checklists and architecture context.")
