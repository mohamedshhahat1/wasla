<div dir="rtl">

# 04 — تحليل الـ System Design

يغطي هذا المستند الـ HLD والـ LLD، والتواصل بين المكونات، ومعمارية البيانات، والنشر الفعلي، ثم الـ scalability والأداء والسعة.
تصنيف المعمارية في [03-architecture-analysis.md](03-architecture-analysis.md)، والأمن في [06-security-assessment.md](06-security-assessment.md)، والاعتمادية في [07-reliability-assessment.md](07-reliability-assessment.md).

> **قاعدة هذا المستند:** لا توجد أرقام traffic أو benchmarks من عندنا. كل رقم أداء مذكور هنا إما من تجربة صغيرة معرّفة، أو من قياس سجله المشروع في وثائقه وموسوم بـ "قياس المشروع".

---

## 1. High-Level Design

### 1.1 المكونات ومسؤولياتها

| المكون | المسؤولية | يعتمد على |
|---|---|---|
| nginx | استقبال الطلبات، حد الحجم، timeouts، توزيع على نسخ الـ API | API |
| API (`app.serve`) | العقد، الصلاحيات، استقبال الـ webhooks، بث SSE | PostgreSQL، Redis، والمزودون في بعض المسارات |
| Worker (`app/workers/runner.py`) | الردود، الوسائط، الفهرسة، الحملات، المتابعات، الفوترة، البريد، الاسترداد | PostgreSQL، Redis، كل المزودين |
| PostgreSQL + pgvector | مصدر الحقيقة لكل شيء، والـ vector search | — |
| Redis | queues، tokens قصيرة العمر، rate limits، cache، streams | — |
| Object storage | الوسائط والنسخ الاحتياطي، والافتراضي للوسائط هو قرص الـ host | — |
| `apps/web` | واجهة الشركات، وtier الجلسة | API |

الرسم: [diagrams/current-architecture.mmd](diagrams/current-architecture.mmd).

### 1.2 تدفقات البيانات الرئيسية

الرسم المفصل لمسار الرسالة: [diagrams/data-flow.mmd](diagrams/data-flow.mmd).

**1) رسالة واردة حتى الرد**

1. Meta ترسل webhook، ويُتحقق من التوقيع على الـ raw body (`app/api/v1/webhooks.py`).
2. كل event يُعالج في savepoint مستقل (`app/services/channel_ingestion_service.py:222`): تحديد الرقم ثم الـ tenant، ثم حفظ الـ event والرسالة والـ contact والمحادثة.
3. يُضاف job واحد لكل محادثة إلى Redis (`app/services/channel_ingestion_service.py:721`)، **قبل commit الـ request**.
4. الـ request يعمل commit ثم يرد 200.
5. الـ worker يحجز الـ job، ثم يثبت ملكية الـ turn في PostgreSQL، ثم يفحص الشروط ويحجز allowance، ثم ينادي OpenAI بلا transaction مفتوحة.
6. الرد يُرسل عبر `MessagingService` بمفتاح idempotency مشتق من الرسالة الأصلية.

**2) رسالة صادرة (ADR-093):** حفظ النية ثم commit، ثم حالة `REQUESTED` ثم commit، ثم نداء Meta، ثم حفظ النتيجة. النتيجة غير المؤكدة تبقى كما هي ولا تُعاد.

**3) مستند جديد:** upload، ثم job بعد الـ commit (`app/services/knowledge_service.py:1194`)، ثم استخراج النص في child process، ثم chunking، ثم embeddings، ثم نشر generation جديدة دون إخفاء القديمة.

**4) تحديث الواجهة:** تغيير في القاعدة، ثم hint في Redis Stream بعد الـ commit، ثم SSE، ثم تعيد الواجهة القراءة من الـ API.

### 1.3 حدود الثقة (Trust boundaries)

| الحد | ما يعبره | ما الذي يتحقق منه | الفجوة |
|---|---|---|---|
| من الإنترنت إلى nginx ثم الـ API | كل طلبات المستخدمين | حد الحجم والمهلة، ثم JWT، ثم العضوية من القاعدة (`app/api/dependencies.py:332`) | TLS غير مفعّل افتراضيًا (ARCH-05) |
| من المزودين إلى الـ webhooks | رسائل وأحداث دفع وبريد | توقيع إجباري قبل أي معالجة | — |
| من المتصفح إلى session tier في Next.js | الدخول والتجديد والخروج | cookie محمية، وفحص Origin وheader خاص | — |
| من session tier إلى الـ API | عنوان المتصفح الأصلي | توقيع HMAC مربوط بالوقت والمسار (`app/core/client_ip_forward.py:143`) | — |
| من التطبيق إلى PostgreSQL | كل البيانات | دور تشغيل بلا صلاحيات إدارية | لا حد بين الشركات داخل القاعدة نفسها (ARCH-09) |
| من الـ worker إلى المزودين | محتوى العملاء يغادر النظام إلى OpenAI وMeta | TLS، ومنع العناوين الداخلية (`app/core/net.py:211`) | شروط معالجة البيانات غير معروفة هنا |
| من ملفات العملاء إلى الاستخراج | PDF وDOCX وXLSX | child process بحدود ذاكرة وCPU (`app/services/pdf_extract_child.py:47`) | ثغرة `pypdf` (ARCH-07) |
| من مخرجات النموذج إلى الأدوات | tool calls | أدوات مسجلة فقط، وقراءة الصلاحية لحظة التنفيذ | — |
| بين الحاويات داخل الـ host | كل الاتصالات الداخلية | لا شيء على مستوى الشبكة | شبكة واحدة بلا TLS داخلي (ARCH-19) |

---

## 2. Low-Level Design

| الجانب | الواقع |
|---|---|
| العقود | Pydantic schemas للدخول والخروج، وclient مولَّد للواجهة مع فحص drift |
| الواجهات الداخلية | Protocols للقنوات والدفع والبريد والتخزين والتحقق من الملكية |
| الحالات | transition tables صريحة: leads (`app/db/models/lead.py:114`)، invoices وpayments (`app/db/models/invoice.py:215`)، top-ups (`app/db/models/topup.py:213`)، عروض الخطط (`app/db/models/custom_plan_offer.py:93`) |
| منطق الأعمال | في `services` و`platform`، وليس في الـ routes |
| الوصول للبيانات | `TenantScopedRepository` بـ filter إجباري، مع استثناءات SQL مباشر (ARCH-11) |
| الـ transaction | واحدة لكل request، والـ commit **قبل** إرسال الرد (`app/api/route.py:45`) |
| الأخطاء | exceptions مركزية تتحول إلى responses بلا stack traces |

نقطة قوة تستحق الذكر: `CommittingRoute` يجعل الرد لا يخرج للعميل إلا بعد نجاح الـ commit. كثير من مشاريع FastAPI تعمل commit بعد إرسال الرد، فيستلم العميل نجاحًا لعملية فشلت.

---

## 3. التواصل بين المكونات

### 3.1 الواجهة والـ backend

</div>

```mermaid
flowchart LR
    subgraph Browser["Browser"]
        ui["React client components"]
        token["Access token in memory"]
        leader["One leader tab holds SSE"]
    end
    subgraph Edge["Next.js server tier"]
        session["Session handlers only"]
        cookie["HttpOnly refresh cookie"]
    end
    subgraph Backend["FastAPI API"]
        rest["REST /api/v1"]
        ticket["POST /events/ticket"]
        sse["GET /events/stream"]
    end
    ui -->|"login, refresh, logout"| session
    session --> cookie
    session -->|"signed browser address"| rest
    ui -->|"all business data, Bearer token"| rest
    leader -->|"single-use ticket"| ticket
    leader -->|"ids and hints only"| sse
    sse -.->|"then refetch"| rest
```

<div dir="rtl">

### 3.2 أنواع التواصل

| المسار | النوع | الآلية |
|---|---|---|
| من المتصفح إلى الـ API | sync | REST وJWT |
| من الـ API إلى المتصفح | push | SSE بعد ticket يُستخدم مرة واحدة |
| من Meta وPaymob وResend إلى الـ API | sync قصير | webhooks بتوقيع |
| من الـ API إلى الـ worker | async | Redis queues |
| من جداول PostgreSQL إلى الـ worker | async | polling مع `FOR UPDATE SKIP LOCKED` وleases |
| من الـ worker إلى المزودين الخارجيين | sync مع timeout | httpx |

### 3.3 أسئلة محددة

| السؤال | الإجابة |
|---|---|
| Message broker | Redis lists مع sorted sets، بكود داخلي. لا RabbitMQ ولا Kafka |
| Ordering | ترتيب الرسائل داخل المحادثة تعطيه القاعدة (`messages.sequence`). الـ queue نفسها FIFO عامة، ولا تضمن ترتيب turns المحادثة الواحدة بين عدة workers |
| Duplicate messages | unique على معرف رسالة WhatsApp، وunique على ‎`(tenant_id, trigger_message_id)`‎ للـ turn، ومفتاح idempotency للإرسال |
| Retry | للأخطاء المعروفة أنها مؤقتة فقط، بـ backoff وjitter (`app/workers/retry.py:93`) |
| Distributed transactions | غير مستخدمة. البديل: ترتيب commits ثابت مع reconciliation |
| Failure propagation | فشل Redis أثناء الـ webhook لا يفشل الـ webhook، ويُستعاد لاحقًا من الـ event log |
| Service discovery | أسماء Docker DNS: `api`، `postgres`، `redis` |
| API versioning | ‎`/api/v1`‎ فقط، والعقد محمي بفحص drift |

### 3.4 تناقض في الكتابة المزدوجة (ARCH-29)

يوجد أسلوبان مختلفان لكتابة القاعدة والـ queue معًا:

- الـ webhook يضيف الـ job **قبل** الـ commit، ويعالج السباق بإعادة محاولة واحدة لخطأ NOT_FOUND (ADR-089).
- المعرفة تستخدم ‎`defer()`‎ لإضافة الـ job **بعد** الـ commit (`app/db/after_commit.py:48`).

كلاهما موثق وله سبب، لكن الأسلوب الثاني أبسط وأوضح، والأول يحتاج معالجة خاصة.

---

## 4. معمارية البيانات

### 4.1 الشكل

قاعدة PostgreSQL 16 واحدة، schema واحد، و70 جدولًا. الـ tenants معزولون بعمود `tenant_id`.

</div>

```mermaid
erDiagram
    TENANTS ||--o{ MEMBERSHIPS : has
    USERS ||--o{ MEMBERSHIPS : joins
    TENANTS ||--o{ CHANNEL_CONNECTIONS : owns
    TENANTS ||--o{ CONTACTS : owns
    CONTACTS ||--o{ CONTACT_IDENTITIES : "reached by"
    CHANNEL_CONNECTIONS ||--o{ CONTACT_IDENTITIES : scopes
    CONTACTS ||--o{ CONVERSATIONS : has
    CHANNEL_CONNECTIONS ||--o{ CONVERSATIONS : carries
    CONVERSATIONS ||--o{ MESSAGES : contains
    MESSAGES ||--o{ MESSAGE_MEDIA : attaches
    CONVERSATIONS ||--o{ AGENT_TURNS : answered_by
    CONVERSATIONS ||--o{ TOOL_EXECUTIONS : records
    TENANTS ||--o{ AGENTS : configures
    AGENTS ||--o{ AGENT_TOOLS : allows
    CONTACTS ||--o{ LEADS : becomes
    CONVERSATIONS ||--o{ FOLLOW_UPS : schedules
    CAMPAIGNS ||--o{ CAMPAIGN_RECIPIENTS : targets
    KNOWLEDGE_BASES ||--o{ DOCUMENTS : holds
    DOCUMENTS ||--o{ DOCUMENT_INDEX_GENERATIONS : indexed_as
    DOCUMENT_INDEX_GENERATIONS ||--o{ DOCUMENT_CHUNKS : contains
    PLANS ||--o{ PLAN_VERSIONS : versioned
    PLAN_VERSIONS ||--o{ SUBSCRIPTIONS : priced_by
    SUBSCRIPTIONS ||--o{ INVOICES : bills
    INVOICES ||--o{ PAYMENTS : settled_by
```

<div dir="rtl">

الرسم يعرض العلاقات الأساسية فقط، وليس كل الـ 190 foreign key.

### 4.2 الملكية والعلاقات

- لا يوجد "مالك" معلن لكل جدول. أي وحدة تستطيع القراءة والكتابة في أي جدول عبر الـ models.
- 58 من 190 foreign keys مركبة تضم `tenant_id`، وهذا يجعل القاعدة نفسها ترفض الربط بين tenant وآخر.
- 15 مرجعًا بين جدولين مرتبطين بـ tenant بلا أي ضمان من القاعدة (ARCH-09، والقائمة في [06-security-assessment.md](06-security-assessment.md#32-المراجع-التي-لا-تتحقق-منها-القاعدة)).
- لا توجد ORM relationships، ولذلك لا يمكن أن يحدث lazy-loading N+1.

### 4.3 الـ indexes والاستعلامات

- 233 index. تصميمها مبني على الاستعلامات، مع partial وcovering indexes.
- `usage_events` لها covering index، و**قياس المشروع** في ADR-081: من 9.4 إلى 7.1 ملي ثانية على 3.9 مليون صف.
- الـ indexes المركبة بـ `tenant_id` والوقت أضيفت في migration 0019، و**قياس المشروع**: من 772 إلى 6 buffers.
- `messages` عليها نحو عشرة indexes، وكل insert يكتب فيها كلها (ARCH-31، خطر محتمل غير مقيس).

### 4.4 الـ vector search

- index واحد HNSW مشترك بين كل الـ tenants (`app/db/models/knowledge.py:560`)، مع filter بالـ tenant.
- المشكلة المعروفة لهذا الشكل هي أن الشركة الصغيرة قد لا تجد نتائجها. المشروع عالجها بـ `hnsw.iterative_scan` و`force_custom_plan` (`app/repositories/knowledge_repository.py:907`)، وهي موثقة في ADR-079.
- **قياس المشروع** في `docs/RAG.md`: recall كامل على 20 سؤالًا عند 45,000 chunk. لا توجد أرقام لحجم أكبر.

### 4.5 الـ transactions والاتساق

| الجانب | الواقع |
|---|---|
| Isolation level | الافتراضي READ COMMITTED |
| منع السباقات | advisory locks في 7 namespaces مركزية (`app/db/advisory_locks.py`)، و`SKIP LOCKED`، وlease tokens، وoptimistic concurrency بـ `If-Match` |
| لماذا ليس SERIALIZABLE | قرار مكتوب ومسبب في `app/services/entitlement_service.py:664` وما بعده |
| أثناء نداء مزود | لا تبقى transaction مفتوحة (ADR-080) |
| Savepoints | 37 موضعًا |
| Read/write separation | غير موجود. engine واحد لكل القراءات والكتابات (`app/db/session.py:78`) |

### 4.6 الـ migrations

143 migration بتسلسل واحد. الـ CI يشغلها صعودًا ثم نزولًا ثم صعودًا، ويقارن النتيجة بالـ models. هذا أعلى من المعتاد.

القيد المهم: بعض الإصدارات لا يعمل معها الكود القديم على الـ schema الجديد (`docs/RUNBOOK.md:1897`). راجع ARCH-14.

### 4.7 الـ caching

- Redis cache للـ query embeddings لمدة 24 ساعة، بمفتاح يخص الـ workspace.
- لا يوجد cache عام لاستجابات الـ API. هذا اختيار آمن مع multi-tenancy.
- الواجهة تعتمد على cache الخاص بـ TanStack Query مربوطًا بجيل الجلسة، فلا تختلط بيانات شركتين بعد تبديل الـ workspace.

### 4.8 الاحتفاظ والنمو (ARCH-20)

| البيانات | سياسة الحذف |
|---|---|
| payload الخاص بالـ webhook | يُمسح بعد 30 يومًا ويبقى الصف |
| الوسائط | الافتراضي صفر، أي احتفاظ دائم (`app/core/config.py:629`) |
| الشركات المحذوفة | purge بعد 30 يومًا |
| `messages`، `usage_events`، `analytics_events`، `audit_logs`، `agent_turns`، `tool_executions`، `email_messages` | **لم يُعثر على حذف دوري** |

التحليلات تُحسب لحظيًا من الجداول الأصلية (ADR-028). المشروع سجل في ADR-081 متى يحتاج rollup: نحو 50 مليون صف في نافذة الاستعلام أو ثانية كاملة للـ dashboard. هذا قرار سليم للمرحلة الحالية.

### 4.9 النسخ الاحتياطي

`pg_dump` يومي مع رفع خارج الـ host، وdrills موثقة لاستعادة عادية وPITR. لكن WAL archiving **غير مفعّل في Compose**، ولذلك الـ RPO الفعلي نحو 24 ساعة (`docs/BACKUP.md:601`)، والهدف المكتوب 5 دقائق (`docs/BACKUP.md:509`). Redis والوسائط خارج النسخ الاحتياطي.

### 4.10 هل تتحمل القاعدة النمو المتوقع؟

**لا يمكن إثبات ذلك من الـ repository.** لا توجد وثيقة تذكر النمو المتوقع، ولم يُختبر النظام تحت حمل. الممكن هو فصل المؤكد عن المحتمل:

| مؤكد | خطر محتمل يحتاج قياسًا |
|---|---|
| ميزانية الاتصالات تكفي حتى 6 عمليات بالإعداد الحالي (القسم 6) | تكلفة الكتابة على `messages` بسبب عدد الـ indexes (ARCH-31) |
| أكبر الجداول بلا سياسة حذف (ARCH-20) | زمن الـ dashboards لأنها تُحسب من الجداول الأصلية |
| لا read replica ولا partitioning، وقرار التأجيل مكتوب بحدود رقمية (ADR-081 وADR-186) | سلوك HNSW فوق 45,000 chunk |
| زمن الاستعادة يزيد مع الحجم لأن النسخ الاحتياطي `pg_dump` كامل | تأثير الشركات الكبيرة على الصغيرة في نفس الجداول |

**الحكم:** التصميم مناسب للبداية ولا يحتاج تغيير schema. أول ما يحتاج عملًا مع النمو هو سياسة الاحتفاظ، ثم النسخ الاحتياطي المستمر، ثم فصل قراءات التحليلات.

---

## 5. النشر الفعلي

الطوبولوجيا كما هي في الملفات: [diagrams/deployment-architecture.mmd](diagrams/deployment-architecture.mmd).

### 5.1 الحالة الحقيقية

**لا توجد بيئة إنتاج ولا staging.** الـ workflow الخاص بالنشر عمل مرتين في أغسطس 2026 وفشل فيهما. الشيء الوحيد المنشور هو ثلاث واجهات preview على Cloudflare Workers، وبلا API خلفها.

| السؤال | الإجابة | الدليل |
|---|---|---|
| كيف صُمم النشر؟ | بناء image ثم push إلى GHCR ثم SSH إلى host واحد ثم Compose | ‎`.github/workflows/deploy.yml:226`‎ وما بعدها |
| ماذا يحدث على الـ host؟ | pull، ثم migrate، ثم `up -d --wait`، ثم فحص readiness | ‎`.github/workflows/deploy.yml:247`‎ |
| فصل البيئات | dev وtest وproduction بالإعدادات. لا staging للـ API | `docs/DEPLOYMENT.md` |
| نشر تغييرات القاعدة | خدمة `migrate` لمرة واحدة بدور قاعدة منفصل، قبل تشغيل الكود الجديد، مع `db_preflight` قبلها وبعدها. لا قاعدة expand/contract إلزامية (ARCH-14) | `scripts/entrypoint.sh:50` |
| الشبكة | bridge واحدة بعنوان ثابت لـ nginx | `docker-compose.prod.yml:836` |
| الأسرار | environment variables مقسمة لكل عملية، وملف واحد لـ Slack | `docker-compose.prod.yml:812` |
| Load balancing | nginx على نسختين من الـ API | `docker-compose.prod.yml:398` |
| Autoscaling / CDN للـ API | لا يوجد | — |
| Health checks | لكل خدمة، مع فصل live عن ready | `app/api/health.py` |
| Rollback | نشر الـ digest السابق، وليس ممكنًا مع كل إصدار | `docs/RUNBOOK.md:825` |
| مزود الاستضافة | غير محدد في أي وثيقة | غير معروف |

### 5.2 المشكلات

1. **ملفات ناقصة على الـ host (ARCH-04):** الـ workflow ينقل ملف Compose ومجلد ‎`nginx/`‎ فقط، بينما ملف Compose يربط ثلاثة ملفات من ‎`deploy/monitoring/`‎ (`docker-compose.prod.yml:758`). في التجربة رفض Docker بدء الـ container عند غياب الملف، فلا يكتمل `up --wait`.
2. **إعداد TLS يُمحى (ARCH-05):** الوثيقة تطلب تعديل `nginx/nginx.conf` على الـ host، والنشر التالي ينقل نسخة الـ repository فوقه.
3. **مساران مختلفان:** النشر يستخدم ‎`/opt/wasla`‎، وsystemd backup يستخدم ‎`/srv/wasla`‎ (`deploy/systemd/wasla-backup.service:26`).
4. **انقطاع مع كل إصدار (ARCH-14):** Compose يعيد إنشاء نسختي الـ API معًا. في تجربة بحاويات بديلة تحتاج 3 ثوانٍ للبدء، فشل 23 من 70 طلبًا خلال نحو 6 ثوانٍ. هذا يوضح السلوك، ولا يقيس زمن التطبيق الحقيقي.

---

## 6. الـ Scalability

| الجانب | الواقع | الحكم |
|---|---|---|
| Horizontal scaling للـ API | ممكن. الحالة المشتركة في PostgreSQL وRedis | جيد |
| Horizontal scaling للـ workers | ممكن بفضل leases و`SKIP LOCKED` | جيد |
| Vertical scaling | محدود الفائدة للـ API والـ worker: كل حاوية عملية Python واحدة بـ event loop واحد (`scripts/entrypoint.sh`)، والحد الحالي 1 CPU. يفيد PostgreSQL وRedis | مفهوم، والتوسع يكون بزيادة العمليات |
| Read/write scalability | كل القراءات والكتابات على نفس القاعدة | مقبول الآن، ويحد التوسع لاحقًا |
| الحالة داخل العملية | عدّاد محلي بديل لحدود الدخول عند تعطل Redis، وSSE hub لكل عملية | مقبول |
| أول حد متوقع في الـ API | **اتصالات Redis**: كل workspace مفتوح يشغل اتصالًا (ARCH-01) | مؤكد محليًا |
| أول حد متوقع في الـ workers | **turn واحد لكل عملية** (ARCH-13) | بالقراءة |
| PostgreSQL | حتى نحو 65 من 97 اتصالًا متاحًا بالإعداد الحالي (`docs/DEPLOYMENT.md:102`)، وكل عملية إضافية تأخذ حتى 15 | يكفي حتى 6 عمليات إجمالًا، مثل 3 API و3 workers. بعدها يلزم رفع `max_connections` أو تصغير الـ pools |
| Stateful على host واحد | PostgreSQL وRedis وقرص الوسائط | يمنع الانتقال لأكثر من host |

---

## 7. الأداء

### 7.1 مؤكد

- لا N+1 من الـ ORM. حلقات فيها queries: 18 موضعًا، وليس بينها دوال list أو view.
- الـ pagination بـ cursor في القوائم الكبيرة، وبـ OFFSET في 7 مواضع خاصة بالمنصة (ARCH-31).
- اتصال القاعدة يُحرَّر أثناء نداء OpenAI.
- استخراج المستندات في child processes بحدود ذاكرة وCPU (`app/services/pdf_extract_child.py:47`).

### 7.2 خطر محتمل

| الخطر | السبب | كيف يُقاس |
|---|---|---|
| زمن الرد تحت الحمل | turn متسلسل لكل عملية، وقد يشمل عدة نداءات LLM | load test مع مزود وهمي بزمن واقعي |
| requests زائدة مع SSE | كل `message.created` يسبب نحو 2 إلى 4 requests لكل inbox مفتوح | قياس في بيئة staging |
| كثرة indexes على `messages` | نحو عشرة لكل insert | `pg_stat_user_indexes` تحت حمل كتابة |
| HTTP client جديد لكل turn (ARCH-28) | لا إعادة استخدام لاتصالات TLS | profiling لزمن الـ handshake |
| event loop مشترك في الـ worker | 13 نوع عمل في عملية واحدة | loop lag metric |
| تكلفة الـ serialization | الردود تمر بـ Pydantic ثم JSON الافتراضي داخل نفس الـ event loop، ولا قياس لها | profiling لأكبر القوائم مثل المحادثات والرسائل |

### 7.3 أداء الـ frontend

- code splitting لكل route تلقائيًا، ولا lazy loading للأجزاء الثقيلة.
- لا توجد قياسات web vitals، فلا يمكن الحكم على السرعة الفعلية.

---

## 8. مشكلات الأنظمة الموزعة

| المشكلة | المعالجة الحالية | الفجوة |
|---|---|---|
| أين يلزم strong consistency؟ | حجز الاستخدام، والفوترة، وملكية الـ turn، ومنع الإرسال المزدوج: كلها transactions وlocks وunique constraints في PostgreSQL | لا فجوة، بشرط بقاء القاعدة واحدة |
| أين تكفي eventual consistency؟ | تحديث الواجهة بـ SSE، وفهرسة المستندات، وحالات التسليم من Meta | أقصى تأخير غير مقيس |
| عمل مكرر | event log ومفاتيح idempotency وclaims | لا فجوة معروفة |
| عامل يموت أثناء العمل | leases وreaper ثم quarantine للحالات غير المؤكدة | الـ turn المتعطل يحتاج شخصًا (ARCH-03) |
| فقدان الـ job نفسه | موجود للوسائط والفهرسة والـ events غير المعالجة | غير موجود للـ agent jobs (ARCH-02) |
| سباق على الـ lease | claims في القاعدة تمنع الأثر النهائي | سباق داخل Redis بين التجديد والتثبيت (ARCH-27) |
| ترتيب الأحداث | sequence في القاعدة | رسالتان سريعتان تنتجان ردين مستقلين، وهو قرار منتج موثق |
| الساعات | الأوقات من الـ workers والقاعدة، والاعتماد على NTP | غير مفحوص |
| الأعطال الجزئية | uncertain delivery لا تُعاد | سليم |
| إشعارات قبل اكتمال الحفظ | الـ hints تُنشر بعد الـ commit | لا تراعي savepoints (ARCH-26) |

---

## 9. السعة والحدود

| المورد | الحد | المصدر |
|---|---|---|
| اتصالات PostgreSQL لكل عملية | 15 (5 + 10) | `app/core/config.py:455` |
| اتصالات Redis لكل عملية | 20 | `app/core/config.py:476` |
| CPU وRAM لكل من API وworker | 1 CPU و1 GB، ونسختان من كل منهما | `docker-compose.prod.yml:398`، `docker-compose.prod.yml:626` |
| موارد PostgreSQL وRedis | بلا حدود معلنة | `docker-compose.prod.yml` |
| ذاكرة Redis | بلا `maxmemory` ولا سياسة eviction | `docker-compose.prod.yml:73` |
| الـ pending queue | بلا حد أقصى | `app/workers/queue.py:983` |
| dead letters | 1,000 | `app/workers/queue.py:124` |
| AI turns المتوازية | turn واحد لكل عملية worker، أي 2 بالإعداد الافتراضي | `app/workers/ai_worker.py:260` |
| rate limit للـ workspace | 300 طلب في الدقيقة لكل الفريق | `app/core/config.py:886` |
| SSE | 5 لكل مستخدم و100 لكل workspace | `app/core/config.py:707` |
| حجم الطلب | 10 MB في nginx | `nginx/nginx.conf:106` |
| OpenAI | 60 ثانية لكل محاولة، وحتى 3 محاولات | `app/integrations/openai/client.py:86` |
| حدود Meta | allowance لكل رقم ولكل portfolio، محفوظ في القاعدة | ADR-123 |

---

## 10. ما يحتاج قياسًا قبل أي قرار توسع

1. عدد الـ workspaces المفتوحة لكل نسخة API مع Redis حقيقي.
2. زمن الرد الكامل من الـ webhook حتى الإرسال، تحت ضغط متدرج.
3. طول الـ pending queue ووقت الانتظار عند إرسال جماعي كبير.
4. أداء الـ vector search فوق 45,000 chunk، ومع شركات بأحجام مختلفة جدًا.
5. حجم `messages` و`usage_events` المتوقع لكل شركة شهريًا.
6. زمن إقلاع التطبيق الحقيقي أثناء النشر.

</div>
