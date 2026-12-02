"""Which workspace the current request works in."""

from app.db.tenancy import DEFAULT_WORKSPACE_ID


def get_workspace_id() -> str:
    """The current request's workspace.

    Until sign-in is added, every request uses the default workspace. Sign-in
    replaces this with the workspace of the signed-in user's organization.
    """
    return DEFAULT_WORKSPACE_ID
