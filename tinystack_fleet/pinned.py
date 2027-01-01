"""Pinned official Supabase Docker template.

The checksums below were taken from supabase/supabase at the pinned commit,
directory docker/. Generation refuses a template whose files differ unless the
user explicitly passes --allow-unpinned-template.
"""
from __future__ import annotations

PINNED_SUPABASE_COMMIT = "e8ff22121786a9cabc457f991259ad37e57983d7"

# sha256 of every upstream file the generator may copy, plus the two top-level files.
PINNED_FILES = {
    ".env.example": "2013e23acbbdce72792689dce22893be7cc9b9b440b4919a7d14f9476a73b9cb",
    "docker-compose.yml": "77f09023b06e58c4bfa5ed000df0604522c36c4e3055836ddda047585dda04d8",
    "volumes/api/envoy/cds.yaml": "b775ca60b6fe0693b81b7371b2b9da6770fc8dcb375355f3944df17c1357a97b",
    "volumes/api/envoy/docker-entrypoint.sh": "8a0c9503764de32ba39e0d81e73629457b13ec42ef19897e30e4918c996d0508",
    "volumes/api/envoy/envoy.yaml": "3697f23b0be9ec5b829f937c600eb9b878f1f778ab510b42ad5e4f14742447e9",
    "volumes/api/envoy/lds.template.yaml": "901925b051f83a9a8d0cd30b2a16087e21fd35dc76a010c62580b3f04bf34c74",
    "volumes/api/kong-entrypoint.sh": "aacdadade6adde6284163ea79e0d88decce0276796ae4749a15f018d56eda933",
    "volumes/api/kong.yml": "d8053e1ac9bda6c8b7d6239928dcbc89fb188efaadeae7441419ffce3c84804d",
    "volumes/db/_supabase.sql": "9dce462adc04137d6afabcf28efa60a6c355270a4b32d7af58891ac4eb964c5f",
    "volumes/db/init/data.sql": "e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855",
    "volumes/db/jwt.sql": "c1d3f5c01e44646c2e533c5a1c111821cc49cb5a4c2534e08cddad61d8fb0339",
    "volumes/db/logs.sql": "f0463ce5030907acef49326d2bffd36002df0718035071be7c99bd7fc897c63d",
    "volumes/db/pooler.sql": "df97ebe148d94cfb92a5e37ebf972dfd496be195f0915ecf14396b2cf50efecb",
    "volumes/db/privileges.sql": "29b76d5f1424297def911fae36b457871368a2ece870e5999e1f656a7a97cd4b",
    "volumes/db/realtime.sql": "7e9e442e7fc4dae05544c07b67bede37a00d84644304dfce4d937134cb4c8f88",
    "volumes/db/roles.sql": "3ad717b225daa38aa982da26750f35641eb404e1eb5e69a763c22236ab96c1b2",
    "volumes/db/webhooks.sql": "46e79bea8f674e0d1fe875c44a12098e456f78e71bc84b4396898e66e5077a13",
    "volumes/functions/deno.jsonc": "a9a29da36c2576f755dd868b9f553a02afdf7d7bccf52e97e65c7f68cf36bfef",
    "volumes/functions/hello/index.ts": "65e7d7ce5d898dd285e660cbab54521fca4bf990c41370f51fad5b4d4cae5f42",
    "volumes/functions/main/events/index.ts": "cb14184ed1649d0c09f22fae9f803395ddb89182d220f5a97bf856e6527db99f",
    "volumes/functions/main/index.ts": "008e39b90dd0e110f579ccb7a5b731631e3884bbd17c7ea3e4f13f23f059ccda",
    "volumes/functions/main/logging.ts": "eb3a2117aef2aaf36330689bbd860830b15764d51b9ce711f9f0bd0cac4f5a99",
    "volumes/functions/main/memory-pressure.ts": "335ae51fb69c8e87faf16bf3a776aa75eaf4146b2dbf1572a2a27f3e233236fd",
    "volumes/functions/main/metrics.ts": "60b6beffece223c717a8425c4672ce626b73a7394b43ee18613768cb34ccb63d",
    "volumes/logs/vector.yml": "a4b0bc849dfc6c37776ded500318c6d3937df089a74fb92a4fb3faf60294b60e",
    "volumes/pooler/pooler.exs": "d844e49f8915021ccbf6af6b769fef7909a723346bfc8f94ddb0433a328e49b1",
    "volumes/proxy/caddy/Caddyfile": "191d9ee48f0c383366b479c7da6056a8cd641b105028cfe1a8415650e5660b79",
    "volumes/proxy/nginx/supabase-nginx.conf.tpl": "3523b558e1058d2a7dd996e44fb70fee56387ac7d84bc75e474658c5074f9503",
    "volumes/realtime/docker-entrypoint.sh": "282ebcb8d78a67081d06e970124b3ba8f7f4e0146c5802e7601ac0f4088b1755",
    "volumes/snippets/.gitkeep": "e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855",
    "volumes/storage/.gitkeep": "e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855",
}

# Every key present in the pinned .env.example. A key outside this list stops generation,
# so a future upstream secret can never be copied through unnoticed.
KNOWN_ENV_KEYS = frozenset(["ADDITIONAL_REDIRECT_URLS", "ANON_KEY", "ANON_KEY_ASYMMETRIC", "API_EXTERNAL_URL", "API_GW_HTTP_PORT", "CERTBOT_EMAIL", "COMPOSE_FILE", "DASHBOARD_PASSWORD", "DASHBOARD_USERNAME", "DISABLE_SIGNUP", "DOCKER_SOCKET_LOCATION", "ENABLE_ANONYMOUS_USERS", "ENABLE_EMAIL_AUTOCONFIRM", "ENABLE_EMAIL_SIGNUP", "ENABLE_PHONE_AUTOCONFIRM", "ENABLE_PHONE_SIGNUP", "FUNCTIONS_MEMORY_LIMIT", "FUNCTIONS_VERIFY_JWT", "GLOBAL_S3_BUCKET", "GOOGLE_PROJECT_ID", "GOOGLE_PROJECT_NUMBER", "IMGPROXY_AUTO_WEBP", "JWT_EXPIRY", "JWT_JWKS", "JWT_KEYS", "JWT_SECRET", "KONG_HTTPS_PORT", "KONG_HTTP_PORT", "LOGFLARE_PRIVATE_ACCESS_TOKEN", "LOGFLARE_PUBLIC_ACCESS_TOKEN", "MAILER_URLPATHS_CONFIRMATION", "MAILER_URLPATHS_EMAIL_CHANGE", "MAILER_URLPATHS_INVITE", "MAILER_URLPATHS_RECOVERY", "MINIO_ROOT_PASSWORD", "MINIO_ROOT_USER", "OPENAI_API_KEY", "PGRST_DB_EXTRA_SEARCH_PATH", "PGRST_DB_MAX_ROWS", "PGRST_DB_SCHEMAS", "PG_META_CRYPTO_KEY", "POOLER_DB_POOL_SIZE", "POOLER_DEFAULT_POOL_SIZE", "POOLER_MAX_CLIENT_CONN", "POOLER_PROXY_PORT_TRANSACTION", "POOLER_TENANT_ID", "POSTGRES_DB", "POSTGRES_HOST", "POSTGRES_PASSWORD", "POSTGRES_PORT", "PROXY_DOMAIN", "REALTIME_DB_ENC_KEY", "REGION", "S3_PROTOCOL_ACCESS_KEY_ID", "S3_PROTOCOL_ACCESS_KEY_SECRET", "SECRET_KEY_BASE", "SERVICE_ROLE_KEY", "SERVICE_ROLE_KEY_ASYMMETRIC", "SITE_URL", "SMTP_ADMIN_EMAIL", "SMTP_HOST", "SMTP_PASS", "SMTP_PORT", "SMTP_SENDER_NAME", "SMTP_USER", "STORAGE_TENANT_ID", "STUDIO_DEFAULT_ORGANIZATION", "STUDIO_DEFAULT_PROJECT", "SUPABASE_PUBLIC_URL", "SUPABASE_PUBLISHABLE_KEY", "SUPABASE_SECRET_KEY", "VAULT_ENC_KEY"])

# Secret-like values that must be unique per project and must not be upstream defaults.
SECRET_KEYS = (
    "POSTGRES_PASSWORD", "JWT_SECRET", "ANON_KEY", "SERVICE_ROLE_KEY", "DASHBOARD_PASSWORD",
    "SECRET_KEY_BASE", "REALTIME_DB_ENC_KEY", "VAULT_ENC_KEY", "PG_META_CRYPTO_KEY",
    "LOGFLARE_PUBLIC_ACCESS_TOKEN", "LOGFLARE_PRIVATE_ACCESS_TOKEN",
    "S3_PROTOCOL_ACCESS_KEY_ID", "S3_PROTOCOL_ACCESS_KEY_SECRET", "MINIO_ROOT_PASSWORD",
)

# Public default values shipped in the official .env.example (not secrets of anyone).
KNOWN_DEFAULT_SECRETS = frozenset({
    "your-super-secret-and-long-postgres-password",
    "your-super-secret-jwt-token-with-at-least-32-characters-long",
    "this_password_is_insecure_and_should_be_updated",
    "UpNVntn3cDxHJpq99YMc1T1AQgQpc8kfYTuRgBiYa15BLrx8etQoXz3gZv1/u2oq",
    "supabaserealtime",
    "your-32-character-encryption-key",
    "your-encryption-key-32-chars-min",
    "your-super-secret-and-long-logflare-key-public",
    "your-super-secret-and-long-logflare-key-private",
    "625729a08b95bf1b7ff351a663f3a23c",
    "850181e4652dd023b7a98c58ae0d2d34bd487ee0cc3254aed6eda37307425907",
    "secret1234",
    "placeholder",
})
DEFAULT_MARKERS = ("your-super", "insecure", "placeholder", "changeme", "change-me")

# Service keys allowed in a generated compose file (allowlist, not denylist).
ALLOWED_SERVICE_KEYS = frozenset({
    "container_name", "image", "restart", "environment", "healthcheck", "depends_on", "volumes",
    "ports", "networks", "command", "entrypoint", "init", "mem_limit", "dns_opt", "dns_search",
    "labels", "user", "working_dir", "hostname", "stop_grace_period", "shm_size", "expose",
    "tty", "stdin_open", "profiles", "pull_policy", "platform",
})
