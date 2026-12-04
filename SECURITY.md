# Security policy

`llm-key-watchdog` reads admin credentials and, only when you opt in, can delete or disable a key. Treat the config and the state file as secrets.

## Reporting a vulnerability

Do not open a public issue that contains a live key, a webhook URL, or a customer payload.

If private vulnerability reporting is enabled for this repository, use it (Security tab, "Report a vulnerability"). The repository owner has to turn that feature on. Until then, contact the owner out of band and do not post the secret.

## What this tool is not

It is not a guarantee that a leaked key will be stopped. Provider exports are delayed. See the limitations in the README. A dry-run does not change anything. A live run only calls the official admin APIs listed there, and only for allowlisted targets.
