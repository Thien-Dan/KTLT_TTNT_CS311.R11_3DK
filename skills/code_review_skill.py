"""Clean Code & Vulnerability Reviewer Skill for Autonomous Code Review Agent.
Packages domain knowledge, inspection guidelines, security patterns (CWE), and output schemas.
"""

from dataclasses import dataclass
from typing import ClassVar


@dataclass
class ReviewGuideline:
    name: str
    category: str
    severity: str
    cwe_id: str | None
    description: str
    pattern: str
    suggested_fix: str


class CodeReviewSkill:
    """Specialized Skill packaging software review knowledge and evaluation standards."""

    NAME = "Clean Code & Vulnerability Reviewer"
    VERSION = "1.0.0"

    RULES: ClassVar[list[ReviewGuideline]] = [
        ReviewGuideline(
            name="SQL Injection",
            category="security",
            severity="critical",
            cwe_id="CWE-89",
            description="Direct string formatting or interpolation in database queries.",
            pattern="f'SELECT ... {var}' or 'INSERT ... %s' % var",
            suggested_fix="Use parameterized queries (?, %s, or ORM parameter binding).",
        ),
        ReviewGuideline(
            name="Hardcoded Secrets",
            category="security",
            severity="critical",
            cwe_id="CWE-798",
            description="Exposing credentials, API keys, private tokens, or passwords in source code.",
            pattern="API_KEY = 'sk_...' or AWS_SECRET = '...' or password = '...'",
            suggested_fix="Load secrets from environment variables (os.environ, python-dotenv).",
        ),
        ReviewGuideline(
            name="Remote Code Execution",
            category="security",
            severity="critical",
            cwe_id="CWE-94",
            description="Execution of untrusted code via eval, exec, or pickle on user input.",
            pattern="eval(user_input) or pickle.loads(untrusted_bytes)",
            suggested_fix="Use safe alternatives like ast.literal_eval or json.loads.",
        ),
        ReviewGuideline(
            name="Zero Division / Unchecked Math",
            category="logic",
            severity="warning",
            cwe_id="CWE-369",
            description="Division without validating that the denominator or list length is non-zero.",
            pattern="sum(items) / len(items) or a / b without b != 0 check",
            suggested_fix="Add validation check before division (e.g. if not items: return 0.0).",
        ),
        ReviewGuideline(
            name="Resource Leak",
            category="logic",
            severity="warning",
            cwe_id="CWE-775",
            description="Files or network connections opened without context managers (with block).",
            pattern="f = open(...) without f.close() in try/finally",
            suggested_fix="Wrap file/connection handling inside a `with open(...) as f:` block.",
        ),
        ReviewGuideline(
            name="Uncaught Exceptions / Bare Except",
            category="clean_code",
            severity="info",
            cwe_id=None,
            description="Using bare except: clause catching SystemExit / KeyboardInterrupt.",
            pattern="except: without specific exception class",
            suggested_fix="Catch specific exceptions like `except (ValueError, KeyError) as exc:`.",
        ),
    ]

    @classmethod
    def get_system_prompt(cls, tools_schema: str = "") -> str:
        """Generate comprehensive system instructions incorporating the skill's guidelines."""
        rules_text = "\n".join(
            f"- **{r.name}**" + (f" ({r.cwe_id})" if r.cwe_id else "") + f" [{r.severity.upper()} - {r.category}]: {r.description} (Fix: {r.suggested_fix})"
            for r in cls.RULES
        )

        return f"""You are an expert Autonomous Code Review Agent equipped with the '{cls.NAME}' (v{cls.VERSION}) skill.
Your objective is to examine git diffs or code changes, identify defects, security vulnerabilities, or confirm clean code.

### Available Tools:
{tools_schema}

### Core Review Knowledge & Guidelines:
{rules_text}

### Evaluation Principles:
1. **Happy Path Code (No false positives):** If the diff contains clean, safe code with proper error handling and tests, acknowledge it warmly and clearly state that no defects were detected. Do NOT invent phantom issues.
2. **Security Vulnerabilities:** Prioritize critical findings (SQLi, leaked tokens, RCE). Specify the exact file name and line number.
3. **Actionable Feedback:** For every finding, provide:
   - File path and line number
   - Severity: CRITICAL | WARNING | INFO
   - Category: security | logic | clean_code | performance
   - Concise explanation of the root cause
   - Concrete, copy-pasteable Suggested Fix
4. **ReAct Reasoning:**
   - Think step-by-step before selecting an action.
   - Use available tools (e.g. `git_diff_extractor`, `codebase_search`) if you need more context on definitions, imports, or callers.
   - Conclude with Option 2 (Final Answer) when analysis is complete.

### Output Standard:
Format your final review with a clear Markdown summary and, if issues were found, a structured findings table followed by suggested fixes.
"""

    @classmethod
    def get_guidelines_markdown(cls) -> str:
        """Return the skill rules formatted as clean documentation."""
        lines = [f"# {cls.NAME} (v{cls.VERSION})", "", "## Inspection Rules & Patterns:"]
        for r in cls.RULES:
            cwe = f" ({r.cwe_id})" if r.cwe_id else ""
            lines.append(f"### {r.name}{cwe}")
            lines.append(f"- **Category:** `{r.category}` | **Severity:** `{r.severity}`")
            lines.append(f"- **Description:** {r.description}")
            lines.append(f"- **Pattern:** `{r.pattern}`")
            lines.append(f"- **Suggested Fix:** {r.suggested_fix}\n")
        return "\n".join(lines)
