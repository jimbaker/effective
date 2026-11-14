"""The `[tool.effective]` reader's public imports, and the config combinator's home. Importing the
package loads only the reader, which imports no parser, so a test session reads it without the
lint."""

from effective.config.reader import config_root, configured

__all__ = ["config_root", "configured"]
