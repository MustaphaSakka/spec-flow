"""Rôles canoniques d'acteurs (agents, humains, système)."""

PRODUCT_AGENT = "product_agent"
SPECIFICATION_AGENT = "specification_agent"
ARCHITECTURE_AGENT = "architecture_agent"
PLANNING_AGENT = "planning_agent"
CODING_AGENT = "coding_agent"
TESTING_AGENT = "testing_agent"
QUALITY_AGENT = "quality_agent"
REVIEW_AGENT = "review_agent"
PR_AGENT = "pr_agent"
SEMANTIC_ANALYZER = "semantic_analyzer"
HUMAN = "human"
MAINTAINER = "maintainer"
OPERATOR = "operator"
SYSTEM = "system"

AI_AGENT_ROLES = frozenset(
    {
        PRODUCT_AGENT,
        SPECIFICATION_AGENT,
        ARCHITECTURE_AGENT,
        PLANNING_AGENT,
        CODING_AGENT,
        TESTING_AGENT,
        QUALITY_AGENT,
        REVIEW_AGENT,
        PR_AGENT,
        SEMANTIC_ANALYZER,
    }
)

EXTERNAL_REFERENCE_ROLES = frozenset(
    {CODING_AGENT, TESTING_AGENT, QUALITY_AGENT, REVIEW_AGENT, PR_AGENT, HUMAN, MAINTAINER, OPERATOR, SYSTEM}
)

TRACE_LINK_ROLES = frozenset(
    {
        PRODUCT_AGENT,
        SPECIFICATION_AGENT,
        ARCHITECTURE_AGENT,
        PLANNING_AGENT,
        CODING_AGENT,
        TESTING_AGENT,
        QUALITY_AGENT,
        HUMAN,
        MAINTAINER,
        OPERATOR,
        SYSTEM,
    }
)

ADMIN_ROLES = frozenset({MAINTAINER, OPERATOR, SYSTEM})
