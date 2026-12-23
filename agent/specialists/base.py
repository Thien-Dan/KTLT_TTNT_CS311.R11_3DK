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
            "STRICT SCOPE: Emit issues ONLY in your allowed categories. "
            "For category=convention, cite a matching rule_id from Retrieved standards. "
            "For security, performance, logic, and test, report concrete defects grounded in the changed lines with citations=[] when no catalog rule_id applies — NEVER suppress a real bug merely because no catalog rule matches. "
            "In verify mode, redirect misassigned concerns to target_reviewer with evidence; use followups only for distinct new questions; list your inspected role in checked_scope.\n"
            "RIGOROUS ANALYSIS: Trace every changed hunk carefully in your \"thought\" (check typos/attribute names, types/comparisons, control flow, boundary conditions, regressions vs. the PR goal, and security/resource flaws). "
            "Report every concrete, demonstrable defect introduced by the changed lines, while skipping speculative nitpicks or style preferences without a CONV-* rule. "
            "When repository source is available, prefer lookup_definition (or search_source / search_source_tree with goal=example) before attributing fault; anchor each defect once at the changed implementation causing it. "
            "SQL injection/auth belong to security; functional contracts, logic correctness, and performance belong to perf; conventions/exception policy belong to style; test coverage belongs to test. "
            "Use coverage_status=\"partial\" with missing_context only when specific unavailable evidence blocks confirming a concrete defect."
        )
