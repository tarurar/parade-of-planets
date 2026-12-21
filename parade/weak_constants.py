"""Bundled offline list of common weak gravitational constants.

Entries are NFC-normalized phrases of at least 16 characters. Only creation
checks for new observations (``observe`` and ``chart``) consult this list,
using exact whole-entry matching with no network access. Reading existing
observations (``interpret`` and ``read``) never consults it.
"""

COMMON_WEAK_CONSTANTS: frozenset[str] = frozenset(
    {
        "0123456789abcdef",
        "1234567890123456",
        "abcdefghijklmnop",
        "abcdefghijklmnopqrstuvwxyz",
        "change me please",
        "correct horse battery staple",
        "gravitational constant",
        "hello world 1234",
        "i love you so much",
        "letmein123456789",
        "my secret phrase",
        "orbital model 02",
        "parade of planets",
        "password12345678",
        "password1234567890",
        "qwerty1234567890",
        "qwertyuiopasdfgh",
        "the quick brown fox",
        "the quick brown fox jumps over the lazy dog",
        "this is a secret",
        "welcome123456789",
    }
)
