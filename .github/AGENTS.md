# CI guidance

Use the central `python scripts/audit.py` entry point. Keep workflow files thin;
do not duplicate suite registration. Separate unprivileged source verification
and package build from protected publication. Grant minimum permissions, pin
external actions, bound timeouts and retries, and do not execute candidate code
inside a privileged publisher. Read compact report artifacts before raw logs.
