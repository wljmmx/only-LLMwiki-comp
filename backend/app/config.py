"""应用配置驱动。LLM 后端由 LLM_BACKEND 切换：ollama | vllm | openai_compat"""

from __future__ import annotations

from functools import lru_cache
from typing import Literal

from pydantic import AliasChoices, Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=(".env", "../.env"),
        env_file_encoding="utf-8",
        extra="ignore",
    )

    env: str = "dev"
    log_level: str = "INFO"

    # LLM
    llm_backend: Literal["ollama", "vllm", "openai_compat"] = "openai_compat"
    llm_model: str = "deepseek-chat"
    llm_timeout: int = 900  # HTTP 请求超时（秒），与 asyncio.wait_for 超时配合（本地大模型推理较慢，需更长超时）
    llm_max_tokens: int = 4096
    llm_temperature: float = 0.1
    # P2-1: LLM 调用弹性
    # 重试次数（0=不重试），指数退避 + 抖动
    # 注：超时时间已调大至 900s，建议将重试次数降低，避免单次调用等待过久
    llm_max_retries: int = 2
    # 重试基础延迟（秒），实际延迟 = base * 2^attempt + jitter
    llm_retry_base_delay: float = 1.0
    # 重试最大延迟（秒）
    llm_retry_max_delay: float = 30.0
    # 并发限流（同时进行的 LLM 请求数）
    llm_concurrency_limit: int = 10
    # P0-1: Wiki 编译时实体编译并发数（限制同时进行的 LLM 调用数）
    # P3-7: 段落编译并行化后同时生效；本地 Ollama 推荐 4-8
    compile_concurrency: int = 4
    # P2-2: Token Bucket 限流（req/s，0 表示不限流）
    llm_rate_limit: float = 0.0
    # 降级后端链（逗号分隔，如 "ollama,vllm"）
    # 主后端失败后按顺序尝试 fallback 后端
    # 留空则不启用降级
    llm_fallback_backends: str = ""

    # ── LLM 阶段并发控制 (P2-2) ──
    # 全局最大并行 LLM 调用数（本地 Ollama 推荐 4-8，API 可设更高）
    llm_max_global: int = 4
    # 各阶段最大并发数（JSON 字符串）
    # 格式: {"section_compile":3,"wiki_generate":1,"entity_resolve":1,"experience_distill":1}
    # 留空则使用内置默认值
    llm_stage_concurrency: str = ""
    # 各阶段超时时间（秒）— 本地 Ollama 大模型推理较慢，统一调大
    llm_timeout_section_compile: int = 600
    llm_timeout_wiki_generate: int = 900
    llm_timeout_entity_resolve: int = 300
    llm_timeout_experience_distill: int = 900
    llm_timeout_index_generate: int = 600
    llm_timeout_document_generate: int = 900

    # LLM 调用缓存（减少重复 API 调用）
    # 设为 False 可关闭缓存
    llm_cache_enabled: bool = True
    # 缓存条目 TTL（秒），默认 300 秒（5 分钟）
    llm_cache_ttl: int = 300
    # 最大缓存条目数，默认 1000
    llm_cache_max_size: int = 1000

    # ── 段落分类配置 ──
    # 是否启用 LLM 段落分类（True=LLM 分类，失败降级关键词；False=仅关键词）
    paragraph_classify_use_llm: bool = True
    # LLM 段落分类每批处理的段落数
    paragraph_classify_batch_size: int = 20

    # Ollama
    ollama_base_url: str = "http://localhost:11434"
    ollama_model: str = "qwen2.5:7b"
    # Ollama 模型驻留内存时间（keep_alive 参数）
    # -1 = 永久驻留（推荐运维知识库等频繁调用场景）
    # 3600 = 1 小时（数字，单位秒）
    # "1h" = 1 小时（字符串，Ollama 支持的格式）
    # 默认 -1（永久驻留），避免模型反复加载导致超时
    ollama_keep_alive: str = "-1"
    # Ollama 思考模式（Qwen3/DeepSeek-R1 等模型支持）
    # True = 开启思考模式（思考内容在 message.thinking 字段，消耗 num_predict 预算）
    # False = 关闭思考模式（推荐运维知识库场景，避免思考耗尽 token 导致空回复）
    ollama_think: bool = False

    # vLLM
    vllm_base_url: str = "http://localhost:8000"
    vllm_model: str = "Qwen2.5-14B-Instruct"

    # OpenAI 兼容（DeepSeek/通义）
    openai_compat_base_url: str = "https://api.deepseek.com/v1"
    openai_compat_api_key: str = ""
    openai_compat_model: str = "deepseek-chat"

    # Embedding（P2-1.1 向量检索）
    # 留空则关闭向量检索，搜索退化为纯关键词
    embedding_model: str = ""
    embedding_dim: int = 1024
    embedding_batch_size: int = 16

    # 搜索分词器（P2-1.5 中文分词优化）
    # - "jieba"：jieba.cut_for_search 搜索引擎模式（默认，中文优先，需 jieba 依赖）
    # - "whitespace"：纯空格切分（向后兼容，无 jieba 依赖）
    # jieba 不可用时自动回退到 whitespace
    search_tokenizer: Literal["whitespace", "jieba"] = "jieba"

    # Neo4j
    neo4j_uri: str = "bolt://localhost:7687"
    neo4j_user: str = "neo4j"
    neo4j_password: str = "password"

    # GraphStore 查询缓存 TTL（秒）
    # 减少重复 Neo4j 只读查询的开销；写操作会全量失效缓存（一致性优先）
    # 环境变量 OPSKG_GRAPH_CACHE_TTL，默认 30 秒
    graph_cache_ttl: float = Field(
        default=30.0,
        validation_alias=AliasChoices("OPSKG_GRAPH_CACHE_TTL", "graph_cache_ttl"),
    )

    # 抽取门控
    confidence_auto: float = 0.85
    confidence_review: float = 0.60
    dedup_cos_threshold: float = 0.92

    # 知识编译
    authority_source_weight: float = 0.5
    authority_recency_weight: float = 0.3
    authority_consensus_weight: float = 0.2
    # P3-2: 知识复利回写校验
    # True 时回写前用 LLM 自校验事实是否由回答支持（避免幻觉污染）
    # 规则校验（非空/支撑/去重）始终运行，此开关仅控制 LLM 校验层
    wiki_writeback_llm_validate: bool = True

    # 文档生成
    doc_gen_max_iter: int = 3
    doc_gen_token_soft: int = 120_000
    doc_gen_token_hard: int = 200_000

    # 认证（P0-2）— 留空则关闭认证（开发模式）
    api_token: str = ""

    # Setup Wizard 一次性 token（P0-3: 防止 setup 端点被滥用）
    # 设置后 /setup/test-* 和 /setup/generate-command 需携带此 token
    # 留空则：bootstrap admin 已配置时要求 admin 登录，未配置时允许首次配置
    setup_token: str = ""

    # Alertmanager webhook 入站 token（P2-2.5）
    # 专用于 POST /events/ingest/alertmanager 端点，支持 Bearer header 或 ?token= query param
    # 留空则回退到 api_token；二者皆空则开发模式放行
    # 用途：Alertmanager 难以发送 Bearer header，通常通过 webhook URL 携带 ?token=xxx
    alertmanager_ingest_token: str = ""

    # CORS 跨域（P0-7）
    # 逗号分隔的允许 origin 列表，如 "http://localhost:5173,https://opskg.example.com"
    # 留空则默认允许 frontend_base_url
    # 设为 "*" 则允许所有（仅开发环境，生产环境不推荐）
    cors_origins: str = ""

    # OIDC / OAuth2 SSO（P3-1 完整 SSO）
    # oidc_providers 是 JSON 字符串，格式：
    # [{"name":"google","display_name":"Google","client_id":"...","client_secret":"...",
    #   "discovery_url":"https://accounts.google.com/.well-known/openid-configuration",
    #   "scopes":["openid","email","profile"]}, ...]
    # 留空则关闭 OIDC SSO
    oidc_providers: str = ""
    # OIDC 用户默认角色（首次登录自动创建）
    oidc_default_role: str = "viewer"
    # 后端公网回调基址（OIDC callback 端点完整 URL = oidc_redirect_base_url + /auth/oidc/{provider}/callback）
    # 留空则从请求 Host header 推断（开发模式可用 http://localhost:8000）
    oidc_redirect_base_url: str = ""
    # 前端登录后的回调页（后端完成 OIDC 后重定向到此 URL 并附带 ?token=...&redirect=...）
    frontend_base_url: str = "http://localhost:5173"

    # SAML 2.0 SSO（S13-1 企业级 SSO 补齐）
    # saml_providers 是 JSON 字符串，格式见 backend/app/auth/saml.py 模块文档
    # 留空则关闭 SAML SSO
    saml_providers: str = ""
    # SAML 用户默认角色（首次登录自动创建）
    saml_default_role: str = "viewer"
    # SAML 严格模式（生产环境推荐 true：验证签名 + 不允许未签名的 assertion）
    saml_strict: bool = True

    # LDAP / Active Directory 认证（S13-2 企业级 SSO 补齐）
    # ldap_providers 是 JSON 字符串，格式见 backend/app/auth/ldap.py 模块文档
    # 留空则关闭 LDAP 认证
    ldap_providers: str = ""
    # LDAP 用户默认角色（首次登录自动创建）
    ldap_default_role: str = "viewer"

    # HA 高可用（P3-4）
    # 实例 ID 用于多实例区分；不传则用 hostname + pid 自动生成
    instance_id: str = ""
    # 部署模式：standalone | replicated
    # standalone: 单实例（默认）
    # replicated: 多实例 + 共享存储（需 NFS 或类似方案）
    deployment_mode: str = "standalone"

    # 数据库后端（P1-6: 存储层迁移评估预留）
    # sqlite: 当前默认，11 个独立 .db 文件（单机）
    # postgresql: 未来迁移目标，支持多实例 HA
    # 评估结论：迁移可行（~1080 行改动），推荐 PostgreSQL（ON CONFLICT/JSONB/tsvector 兼容性最佳）
    # 迁移路径：6 阶段渐进式（低风险单 DB → 共享 auth.db → 共享 events.db → FTS5 重写 → 备份重写）
    db_backend: Literal["sqlite", "postgresql"] = "sqlite"
    # PostgreSQL 连接串（db_backend=postgresql 时使用）
    # 格式：postgresql://user:password@host:5432/opskg
    database_url: str = ""

    # MCP 工具权限控制（P2-5）
    # JSON 字符串，格式：{"tool_name": "min_role", ...}
    # 角色层级：viewer < operator < admin
    # 留空则使用工具默认权限（见 TOOL_REQUIRED_ROLES）
    # 示例：{"transition_incident": "admin", "merge_topology_aliases": "admin"}
    mcp_tool_permissions: str = ""
    # MCP 工具权限检查是否严格模式
    # True: 未登录用户（dev 模式）拒绝所有需权限的工具
    # False: 未登录用户（dev 模式）放行所有工具（向后兼容）
    mcp_permission_strict: bool = False

    # 实时协作 Hub 上限（S16-4 多房间压测防护）
    # 单实例最大房间数；超过则新房间创建被拒绝
    collab_max_rooms: int = 1000
    # 单房间最大连接数；超过则新连接被拒绝（房间满）
    collab_max_connections_per_room: int = 50

    # API 限流（slowapi）— 默认启用，可通过 OPSKG_RATE_LIMIT_ENABLED=0 关闭
    # 全局默认 60 req/min/IP；登录端点 10/min；MCP 工具调用 30/min
    rate_limit_enabled: bool = Field(
        default=True,
        validation_alias=AliasChoices(
            "OPSKG_RATE_LIMIT_ENABLED", "rate_limit_enabled"
        ),
    )
    rate_limit_default: str = Field(
        default="60/minute",
        validation_alias=AliasChoices(
            "OPSKG_RATE_LIMIT_DEFAULT", "rate_limit_default"
        ),
    )
    rate_limit_login: str = Field(
        default="10/minute",
        validation_alias=AliasChoices(
            "OPSKG_RATE_LIMIT_LOGIN", "rate_limit_login"
        ),
    )
    rate_limit_mcp: str = Field(
        default="30/minute",
        validation_alias=AliasChoices(
            "OPSKG_RATE_LIMIT_MCP", "rate_limit_mcp"
        ),
    )

    # 审计日志 — 默认启用，可通过 OPSKG_AUDIT_LOG_ENABLED=0 关闭
    # 仅记录写操作（POST/PUT/PATCH/DELETE），GET/OPTIONS/HEAD 跳过
    # audit_log_paths：额外跳过的路径（逗号分隔），如 "/api/health,/api/ping"
    audit_log_enabled: bool = Field(
        default=True,
        validation_alias=AliasChoices(
            "OPSKG_AUDIT_LOG_ENABLED", "audit_log_enabled"
        ),
    )
    audit_log_paths: str = Field(
        default="",
        validation_alias=AliasChoices(
            "OPSKG_AUDIT_LOG_PATHS", "audit_log_paths"
        ),
    )

    # P2-3.7 回滚执行链路（ArgoCD / Jenkins）
    # 默认 dry_run（安全默认），仅返回预览不触发实际回滚
    # 环境变量：OPSKG_ROLLBACK_DEFAULT_TARGET
    rollback_default_target: str = Field(
        default="dry_run",
        validation_alias=AliasChoices(
            "OPSKG_ROLLBACK_DEFAULT_TARGET", "rollback_default_target"
        ),
    )

    # P2-3.5 按 change_type 区分关联时间窗口
    # JSON 字符串，键为 change_type（如 deployment/config_change/default），值为分钟数
    # 留空则使用内置默认：deployment=120, config_change=60, default=30
    # 示例：OPSKG_CHANGE_TYPE_WINDOWS='{"deployment": 120, "config_change": 60}'
    change_type_windows: str = Field(
        default="",
        validation_alias=AliasChoices(
            "OPSKG_CHANGE_TYPE_WINDOWS", "change_type_windows"
        ),
    )

    # ArgoCD 后端配置（留空则禁用 ArgoCD 后端）
    # 环境变量：OPSKG_ARGOCD_URL / OPSKG_ARGOCD_TOKEN / OPSKG_ARGOCD_APP_NAME
    argocd_url: str = Field(
        default="",
        validation_alias=AliasChoices("OPSKG_ARGOCD_URL", "argocd_url"),
    )
    argocd_token: str = Field(
        default="",
        validation_alias=AliasChoices("OPSKG_ARGOCD_TOKEN", "argocd_token"),
    )
    argocd_app_name: str = Field(
        default="",
        validation_alias=AliasChoices("OPSKG_ARGOCD_APP_NAME", "argocd_app_name"),
    )

    # Jenkins 后端配置（留空则禁用 Jenkins 后端）
    # 环境变量：OPSKG_JENKINS_URL / OPSKG_JENKINS_USER / OPSKG_JENKINS_TOKEN / OPSKG_JENKINS_ROLLBACK_JOB
    jenkins_url: str = Field(
        default="",
        validation_alias=AliasChoices("OPSKG_JENKINS_URL", "jenkins_url"),
    )
    jenkins_user: str = Field(
        default="",
        validation_alias=AliasChoices("OPSKG_JENKINS_USER", "jenkins_user"),
    )
    jenkins_token: str = Field(
        default="",
        validation_alias=AliasChoices("OPSKG_JENKINS_TOKEN", "jenkins_token"),
    )
    jenkins_rollback_job: str = Field(
        default="rollback",
        validation_alias=AliasChoices(
            "OPSKG_JENKINS_ROLLBACK_JOB", "jenkins_rollback_job"
        ),
    )


@lru_cache
def get_settings() -> Settings:
    return Settings()
