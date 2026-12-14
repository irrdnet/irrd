# Note that version is also in pyproject.toml
__version__ = "4.4.10"
ENV_MAIN_PROCESS_PID = "IRRD_MAIN_PROCESS_PID"
META_KEY_HTTP_CLIENT_IP = "HTTP-Client-IP"
# Metadata keys IRRD fills itself, not accepted from a client
META_KEYS_INTERNAL = [
    META_KEY_HTTP_CLIENT_IP,
    "From",
    "HTTP-User-Agent",
    "HTTP-User-Email",
    "HTTP-User-ID",
    "Message-ID",
    "Date",
    "Subject",
]
