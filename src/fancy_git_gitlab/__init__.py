"""GitLab.com and Self-Managed adapter for fancy-git. Standard library only."""

from .client import GITLAB_COM, GitLabClient, GitLabResponse, TokenType, normalize_base_url, project_path
from .provider import GitLabProvider

__all__ = [
    "GITLAB_COM",
    "GitLabClient",
    "GitLabProvider",
    "GitLabResponse",
    "TokenType",
    "normalize_base_url",
    "project_path",
]

__version__ = "0.1.0"
