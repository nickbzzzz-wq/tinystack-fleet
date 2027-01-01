# Security

Do not report secrets or real user records publicly. For a suspected
vulnerability, use GitHub private vulnerability reporting on this repository
if it is enabled, or contact the maintainers privately through the repository.

Supported versions: only the latest 0.2.x preview.

Notes:

- Generated `.env` files are mode 0600 and fleet directories are 0700 on POSIX.
  On Windows use WSL2, because Windows ACLs are not managed by this tool.
- Backups contain database contents and storage files, including personal data.
  They are written with mode 0600 and are not encrypted. Store them safely.
- Backups do not contain `.env` secrets. Keep `.env` separately.
- `verify` restores into a temporary container on an internal Docker network
  without published ports and removes it afterwards.
- This is a preview, not a certified production configuration. Review the
  upstream Supabase security guidance, your reverse proxy, RLS and firewall
  before exposing a deployment.
