"""Base class for domain-specific Specialist Review Agents."""

from typing import ClassVar

from agent.config import AgentConfig
from agent.dispatcher import ToolDispatcher
from agent.logger import AgentLogger
from agent.memory import ExternalMemory
from agent.workflow import AnalysisResult, LLMEngine, ReActAnalyzer
from tools.rag_tools import KnowledgeRetrieverTool


class AbstractSpecialist(ReActAnalyzer):
    """Abstract base specialist configuring role-specific focus, system prompt, and RAG filters."""

    role: str = "general"
    rag_categories: ClassVar[list[str]] = []
    focus_rule_ids: ClassVar[list[str]] = []
    specialist_description: str = "General code review specialist."

    def __init__(
        self,
        config: AgentConfig | None = None,
        dispatcher: ToolDispatcher | None = None,
        llm_engine: LLMEngine | None = None,
        logger: AgentLogger | None = None,
        repo_root: str = ".",
        retriever: KnowledgeRetrieverTool | None = None,
        memory_db_path: str = "logs/checkpoints.db",
        github_client=None,
    ) -> None:
        super().__init__(
            config=config,
            dispatcher=dispatcher or ToolDispatcher(memory=ExternalMemory(memory_db_path)),
            llm_engine=llm_engine,
            logger=logger,
            repo_root=repo_root,
            retriever=retriever,
            github_client=github_client,
        )
        self.retriever = self.retriever.current()
        unknown = set(self.focus_rule_ids) - self.retriever.by_id.keys()
        if unknown:
            raise ValueError(f"Unknown specialist rules: {sorted(unknown)}")
        self.focus_rule_ids = sorted(set(self.focus_rule_ids) | {
            rule["rule_id"] for rule in self.retriever.rules
            if rule["category"] in self.rag_categories or rule['content_kind'] == 'project_context'
        })

    def __call__(self, state) -> AnalysisResult:
        result = super().__call__(state)
        scoped = [issue for issue in result.issues
                  if all(c.rule_id in self.focus_rule_ids for c in issue.citations)
                  and (issue.citations or issue.category in self.rag_categories)]
        excluded = len(result.issues) - len(scoped)
        return result.model_copy(update={"issues": scoped, "complete": result.complete and not excluded,
                                         "coverage_status": 'partial' if excluded else result.coverage_status,
                                         "missing_context": result.missing_context + ([f"Có {excluded} phát hiện nằm ngoài phạm vi {self.role}; cần đối chiếu lại phân công."] if excluded else []),
                                         "unsupported_count": result.unsupported_count + excluded})

    def get_specialist_system_prompt(self) -> str:
        """Return specialized instructions for this reviewer role."""
        allowed_category_map = {
            "security": "security",
            "perf": "performance, logic",
            "style": "convention",
            "test": "test",
        }
        allowed_categories = allowed_category_map.get(self.role, ", ".join(self.rag_categories) or "all")
        return (
            f"You are the {self.role.upper()} Code Review Specialist.\n"
            f"Responsibility: {self.specialist_description}\n"
            f"Allowed issue categories for your role: {allowed_categories}.\n"
            "STRICT SCOPE: Emit issues ONLY in your allowed categories and only citing rules shown in your Retrieved standards. "
            "In verify mode, redirect a misassigned concern to the responsible target_reviewer with evidence. "
            "Use followups only for distinct new questions. Do not send the current concern back during reconciliation. "
            "Use out_of_scope only for non-actionable scope notes. Explicitly list your own inspected role in checked_scope. "
            "Only category=convention requires a retrieved rule_id; security/performance/logic/test may use citations=[] when grounded in changed code.\n"
            "PRECISION FIRST: Report only concrete, demonstrable defects introduced by the changed lines. "
            "Do NOT report speculative edge cases, style preferences without a matching team CONV-* rule, or issues already prevented by guards/types. "
            "Only when no concern is assigned and your domain is resolved without defects, return coverage_status=\"full\" with issues=[] directly. "
            "For a specific name use lookup_definition from the importing file, including for return type checks. "
            "If unavailable, locate the symbol using search_source in the known file before read_source. "
            "For a specific definition or example choose goal=example, cite the corresponding complete definition. "
            "Only use all or absence if the question actually requires exhaustive search. "
            "Use search_source_tree for unknown paths. Choose a narrow relevant prefix and a precise symbol. "
            "For exhaustive searches set pages=6 and limit=20. Follow next_offset with the same query and prefix "
            "until search_complete. Do not start overlapping searches while the first is pending. "
            "Anchor a defect once where the changed implementation causes it. A forwarding caller is evidence only "
            "unless it introduces an independent defect. Read the implementation before attributing fault. "
            "For a forwarding caller, report upstream evidence in out_of_scope and reserve the finding for the owner. "
            "A missing hypothetical requirement alone is not a blocker. Resolve the actual question using source and "
            "state limitations explicitly. If a concrete dependency is still missing, remain partial. "
            "Use read_source/search_source/search_source_tree/knowledge_retriever when specific verification work needs evidence beyond the supplied diff. "
            "A changed producer or function contract may require reading consumers/callers outside the diff. Use bounded search rather than guessing paths or callers. "
            "SQL injection/parameter binding and authorization belong to security. "
            "Functional output/data contracts, defaults and mapping-key precedence belong to perf/logic; exception policy belongs to style (PEP8:E722 is bare except: only; GoogleStyle:2.4 for evidenced exception-policy defects). "
            "Reuse already-read evidence; use coverage_status=\"partial\" with missing_context ONLY when specific unavailable evidence blocks confirming a concrete defect in your own domain — never mark partial merely because other files in the repository were not read."
        )
