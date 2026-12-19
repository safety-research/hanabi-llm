"""Anthropic client factory.

By default this uses the SDK's standard credential chain (ANTHROPIC_API_KEY, `ant auth login`, ...).
If a module named `claude_client_local` is importable (it is git-ignored), its make_client(org, async_) is used
instead, e.g. for an organization-specific auth setup; `--org` is passed through to it.
"""
import anthropic


def make_client(org: str = "", async_: bool = True):
    try:
        import claude_client_local
    except ImportError:
        cls = anthropic.AsyncAnthropic if async_ else anthropic.Anthropic
        return cls(max_retries=10)
    return claude_client_local.make_client(org, async_)
