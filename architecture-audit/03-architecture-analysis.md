<div dir="rtl">

# 03 — تحليل المعمارية

يجيب هذا المستند عن سؤال واحد: **ما المعمارية المنفذة فعلًا؟** ويغطي شكل النظام، وتنظيم الكود، وحدود الـ domains، والـ frontend، والـ AI، والجانب المؤسسي، ثم مصفوفة التصنيف الكاملة.
التواصل والبيانات والنشر في [04-system-design-analysis.md](04-system-design-analysis.md). المشكلات مذكورة بمعرفاتها، وتفاصيلها في [08-technical-debt.md](08-technical-debt.md#4-سجل-المشكلات).

---

## 1. التصنيف النهائي

**Wasla هو Layered Monolith متعدد العمليات، برسائل غير متزامنة في الخلفية، وقاعدة بيانات واحدة مشتركة بين كل الـ tenants.**

المعمارية الكاملة مرسومة في [diagrams/current-architecture.mmd](diagrams/current-architecture.mmd).

### 1.1 الأدلة

| السؤال | الإجابة | الدليل |
|---|---|---|
| كم تطبيقًا قابلًا للنشر المستقل؟ | واحد في الـ backend، وثلاثة في الـ frontend | image واحدة في `docker-compose.prod.yml`، وثلاثة ملفات `wrangler.jsonc` |
| كم خدمة backend؟ | واحدة بأدوار مختلفة: `api`، `worker`، `migrate` | `app/main.py:109`، `app/workers/runner.py:161` |
| هل توجد حدود خدمات حقيقية؟ | لا. لا يوجد نداء شبكي بين أجزاء الـ backend | تحليل الـ imports |
| هل يمكن تشغيل الأجزاء مستقلة؟ | يمكن فصل أنواع الـ workers إلى عمليات بـ `WORKER_KINDS`، من نفس الكود ونفس القاعدة | `app/workers/runner.py:127` |
| هل تتشارك القاعدة؟ | نعم، PostgreSQL واحدة وRedis واحد | `docker-compose.prod.yml` |
| هل الاقتران قوي؟ | بين الـ domains نعم. راجع القسم 4 | تحليل آلي |
| هل هو موزع فعلًا؟ | جزئيًا: عدة عمليات على host واحد، ولها مشكلات الأنظمة الموزعة (تكرار، ترتيب، leases) | `app/workers/queue.py` |
| هل يُطبَّق الشكل بثبات؟ | الطبقات ثابتة في الأسماء، وفيها استثناءات محددة. راجع القسم 2 | تحليل آلي |

### 1.2 لماذا ليس Distributed Monolith؟

أعراض الـ Distributed Monolith هي خدمات منفصلة تتنادى متزامنًا عبر الشبكة وتُنشر معًا اضطرارًا. هنا `api` و`worker` **نفس الكود** ويُنشران معًا عمدًا، ولا ينادي أحدهما الآخر عبر HTTP. الاتصال بينهما عبر Redis وPostgreSQL فقط. هذا شكل سليم للـ Monolith.

---

## 2. تنظيم الكود

### 2.1 الطبقات

</div>

```
api  →  services  →  repositories  →  db/models
             ↓
        integrations / channels / agents
workers →  services
```

<div dir="rtl">

الاتجاه العام سليم: أكبر الأعداد المقيسة تسير للداخل (`services → repositories` فيها 148 import، و`services → db` فيها 339، و`api → services` فيها 82).

</div>

```mermaid
flowchart TD
    api["api"]
    workers["workers"]
    platform["platform"]
    agents["agents"]
    services["services"]
    schemas["schemas"]
    repositories["repositories"]
    integrations["integrations"]
    channels["channels"]
    db["db models"]
    core["core"]

    api -->|82| services
    api -->|64| schemas
    api -->|12| platform
    api -->|11| repositories
    workers -->|50| services
    workers -->|5| agents
    platform -->|33| services
    agents -->|18| services
    services -->|148| repositories
    services -->|339| db
    services -->|49| integrations
    services -->|31| channels
    repositories -->|82| db
    integrations -->|9| channels
    channels -->|12| db
    db -->|12| core

    services -.->|"15 reversed"| workers
    services -.->|"5 reversed"| agents
    services -.->|"1 reversed"| platform
    schemas -.->|"23 reversed"| services
    schemas -.->|"6 reversed"| repositories
    integrations -.->|"3 reversed"| services
    core -.->|"1 reversed"| db
```

<div dir="rtl">

الأسهم المتصلة هي الاتجاه المتوقع، والمتقطعة هي الاتجاه المعكوس. الأرقام هي عدد الـ imports على مستوى الوحدة. السهم من `integrations` إلى `services` يجمع import واحدًا للـ services واثنين للـ repositories.

### 2.2 هل الـ domain مستقل عن الأطر والبنية التحتية؟

**لا، جزئيًا فقط:**

- مستقل عن HTTP: `fastapi` مستورد في `api` و`main` و3 ملفات في `core` فقط. وservice واحدة تستورد Starlette وهي `app/services/realtime.py`.
- غير مستقل عن التخزين: 85 ملف service يستورد SQLAlchemy، و8 تستورد Redis، و4 تستورد httpx.
- الـ ORM models **هي** الـ domain model. لا توجد entities منفصلة.

هذا الاختيار **مقبول** لهذا الحجم. فصل كامل للـ domain سيضيف مئات الـ mappers دون فائدة عملية واضحة.

### 2.3 قواعد موثقة لا يتبعها الكود (ARCH-11)

| القاعدة المكتوبة | الواقع المقيس |
|---|---|
| "Repositories are the only place database queries are written" في `app/repositories/base.py:3` | 161 SQL statement في 39 ملف service، و57 في 9 ملفات `platform`، مقابل 242 في الـ repositories |
| الـ services: "No raw HTTP, no direct SQL" في `ARCHITECTURE.md:81` | نفس الأرقام السابقة |
| "Services own no transaction" في `ARCHITECTURE.md:88` | commits صريحة في 10 ملفات service وملف واحد في `platform` |

مواضع الـ commits داخل الـ services:

- `app/services/auth_service.py:411` و`app/services/auth_service.py:655`
- `app/services/campaign_service.py:2547` و‎`:2681`‎ و‎`:2842`‎
- `app/services/checkout_service.py:420`
- `app/services/email_verification_service.py:445`
- `app/services/media_retention_service.py` في 4 مواضع، و`app/services/media_upload_service.py` في موضعين
- `app/services/payment_reconciliation_service.py` في 9 مواضع
- `app/services/recurring_service.py` في 7 مواضع
- `app/services/refund_service.py:184` و‎`:206`‎
- `app/services/topup_service.py:297`

كثير من هذه الـ commits **مقصود وصحيح**: لا يجوز أن تبقى transaction مفتوحة أثناء نداء مزود خارجي (ADR-080 وADR-093). المشكلة في القاعدة المكتوبة التي لم تعد تصف الكود، وفي غياب قاعدة بديلة تقول متى يجوز الـ commit داخل service.

### 2.4 اتجاه اعتماديات معكوس (ARCH-12)

| الاتجاه | المواضع | السبب |
|---|---|---|
| `services → workers` (15) | `channel_ingestion_service.py:86`، `embedding_switch.py:70`، `knowledge_service.py:95`، `media_horizons.py:31`، `media_recovery_service.py:48`، `metrics_service.py:73`، `whatsapp_service.py:46` | تعريف الـ queues موجود داخل `app/workers` فتضطر الـ services لاستيراده |
| `services → agents` (5) | `agent_service.py:17`، `chunking.py:58`، `follow_up_service.py:61`، `knowledge_preview_service.py:24`، `retrieval_service.py:45` | دوال مشتركة مكانها داخل `agents` |
| `services → platform` (1) | `account_service.py:64` | قواعد هرم الأدوار |
| `schemas → services` (23) | منها `app/schemas/campaign.py:47`، `app/schemas/billing.py:32`، `app/schemas/follow_up.py:35` | الـ schemas تستورد ثوابت وأنواعًا من الـ services |
| `schemas → repositories` (6) | منها `app/schemas/analytics.py:23`، `app/schemas/campaign.py:45`، `app/schemas/lead.py:33`، `app/schemas/usage.py:19` | أنواع نتائج الاستعلام |
| `integrations → services/repositories` (3) | `app/integrations/whatsapp/adapter.py:93`، ‎`:94`‎، ‎`:95`‎ | الـ adapter يقرأ الحساب والقالب والـ credential بنفسه |
| `core → db` (1) | `app/core/dependencies.py:19` | نوع الـ session |

المسارات المختصرة في العمود الثاني كلها داخل ‎`app/services/`‎.

**لا توجد module cycles** عند تحميل الوحدات. عند حساب الـ imports داخل الدوال تظهر ثلاث دورات صغيرة، كل منها بين وحدتين: `core.object_store` و`core.storage`، و`follow_up_sequences` و`follow_up_settings_service`، و`email_templates` و`email_translations`.

### 2.5 لا يوجد ما يفرض القواعد

لا يوجد import-linter ولا اختبار معماري في الـ backend. المفارقة أن الـ frontend يفرض حدوده فعلًا بـ ESLint في `frontend/packages/config/eslint/index.js`.

### 2.6 الـ Dependency Injection وقابلية الاختبار

- الـ composition root هو `app/api/dependencies.py`، ويستورد 62 وحدة. هذا طبيعي لملف دوره التجميع.
- الـ services تُبنى بـ constructor injection وتستقبل session وsettings وclients.
- المزودون الخارجيون يمكن استبدالهم في الاختبارات، ولهذا تعمل آلاف الاختبارات دون OpenAI أو Meta.
- الحد العملي: كثير من الـ services تنشئ الـ repositories بنفسها داخل الـ constructor، مثل `app/services/messaging_service.py:376` وما بعدها. هذا يجعل اختبارات الـ integration هي الأساس (3,645 مقابل 2,166 unit)، وهو اختيار مقبول هنا.

### 2.7 أحجام غير صحية (ARCH-10)

| العنصر | الحجم | الموقع |
|---|---|---|
| `CampaignService` | 3,293 سطرًا، 63 method | `app/services/campaign_service.py:331` |
| `FollowUpService` | 1,351 سطرًا، 32 method | `app/services/follow_up_service.py:208` |
| `AgentOrchestrator` | 1,239 سطرًا، و16 معاملًا في الـ constructor | `app/agents/orchestrator.py:435` |
| `CheckoutService` | 1,220 سطرًا | `app/services/checkout_service.py:175` |
| ‎`answer()`‎ | 453 سطرًا | `app/agents/orchestrator.py:514` |
| ‎`dispatch_batch()`‎ | 412 سطرًا | `app/services/campaign_service.py:1953` |
| ‎`_dispatch()`‎ | 395 سطرًا و15 معاملًا | `app/services/messaging_service.py:986` |

241 دالة من 3,991 تتجاوز 60 سطرًا، و66 تتجاوز 100 (الأعداد تشمل التعليقات والـ docstrings). هذا يخالف قاعدة المشروع نفسه في `claude.md` §52 و§61.

---

## 3. هل الـ layers مفيدة هنا؟

نعم، والأفضل الإبقاء عليها. Package-by-Layer يصبح مؤلمًا عندما يحتاج تغيير واحد في domain إلى المرور على مجلدات كثيرة. هذا بدأ يظهر: إضافة ميزة في الحملات تلمس `services` و`repositories` و`schemas` و`api` و`workers` و`db`. العلاج المقترح ليس قلب كل شيء إلى Vertical Slice، بل **تجميع الـ domains الكبيرة في packages داخل كل طبقة وفرض حدودها**. التفاصيل في [09-migration-feasibility.md](09-migration-feasibility.md#41-monolith--modular-monolith).

---

## 4. حدود الـ domains

### 4.1 القياس

صُنفت الوحدات إلى domains بأسمائها، ثم قيست الاعتماديات بينها. التصنيف من عمل هذا التدقيق، والأرقام تقريبية بقدر دقة الأسماء.

| المقياس | القيمة |
|---|---|
| imports داخل نفس الـ domain | 864 |
| imports بين domains مختلفة | 690، أي 44% من مجموع الـ imports بين وحدات الـ domains |
| imports تلمس الكود المشترك | 1,179 |
| أزواج domains متصلة | 73، منها **45 في الاتجاهين** |
| domains داخل دورة واحدة كبيرة | 14 من 15 (كل الـ domains ما عدا email) |
| Foreign keys داخل نفس الـ domain | 66 |
| Foreign keys بين domains | 68 |
| Foreign keys إلى `tenants` | 56 |

أكثر الاتجاهات العابرة: `billing → platform` (33)، `billing → channels` (31)، `conversations → channels` (29)، `campaigns → channels` (25)، `billing → identity` (22)، `channels → conversations` (18)، `ai → knowledge` (17).

### 4.2 ماذا يعني هذا؟

- الـ domains **تعكس مسؤوليات أعمال حقيقية**: billing وcampaigns وknowledge وcrm أسماء من لغة المنتج، وقواعدها مكتوبة ومختبَرة.
- لكنها **ليست bounded contexts**: أي domain يستطيع استيراد models وrepositories أي domain آخر، ولا يوجد public interface معلن لأي منها.
- الدورة الكبيرة على مستوى الـ domains لا تظهر على مستوى الوحدات لأن الملفات صغيرة ومتخصصة. لذلك يعمل الكود دون مشاكل، لكن **فصل أي domain اليوم يعني لمس أغلب الباقي**. هذا أهم رقم في تقدير تكلفة Microservices.

### 4.3 الاقتران المبرر

جزء كبير من الاقتران طبيعي: كل شيء في منصة WhatsApp يمر بالقنوات والمحادثات، والفوترة تعد الاستخدام من كل مكان. المطلوب ليس إلغاء الاقتران، بل **جعله صريحًا وفي اتجاه واحد حيث يمكن**.

---

## 5. معمارية الـ frontend

### 5.1 الشكل العام

Monorepo بثلاثة تطبيقات مستقلة البناء وحزم مشتركة:

| الجزء | الدور |
|---|---|
| `apps/web` | تطبيق الشركات: inbox، contacts، leads، knowledge، agents، billing، channels، team، settings |
| `apps/console` | واجهة طاقم المنصة، وهي الآن هيكل فقط (ARCH-24) |
| `apps/marketing` | موقع static بـ Astro |
| `packages/api-client` | client مولَّد من `openapi.json`، مع فحص drift في الـ CI |
| `packages/ui` | مكونات مبنية على Radix، مقسمة إلى `primitives` و`composites` |
| `packages/session`، `packages/i18n`، `packages/config` | الجلسة واللغات وقواعد الأدوات |

### 5.2 الـ rendering وجلب البيانات

- الصفحات server components رقيقة تعيد client components. 77 من 117 ملف tsx في `apps/web` تبدأ بـ ‎`"use client"`‎.
- **بيانات الأعمال تُجلب من المتصفح مباشرة من الـ API** بـ TanStack Query والـ client المولَّد. الـ server في Next يتعامل مع الجلسة فقط (`frontend/apps/web/lib/server/session-handlers.ts:516`).
- الـ routing بـ Next App Router: مجموعة ‎`(app)`‎ للصفحات التي تحتاج جلسة، وصفحات عامة للدخول والتسجيل والدعوات. اللغة تأتي من cookie ثم `Accept-Language`، ولا تظهر في الـ URL (`frontend/apps/web/i18n/request.ts`).
- معالجة الأخطاء: `frontend/apps/web/app/error.tsx` تعرض رسالة مترجمة حسب كود الخطأ مع `request_id`، ولا تعرض نص الخطأ الداخلي. الأخطاء لا تُرسل إلى أي نظام مراقبة (ARCH-17).
- لا توجد server actions ولا ISR ولا `next/dynamic` ولا `React.lazy`. الـ code splitting هو التقسيم التلقائي لكل route.

إذن الوصف الدقيق: **Hybrid Rendering: shell من السيرفر، والبيانات CSR.** وهو **BFF جزئي للجلسة فقط**.

### 5.3 الجلسة

- الـ access token في الذاكرة فقط (`frontend/packages/session/src/browser/token-holder.ts`).
- الـ refresh token في cookie باسم ‎`__Host-wasla_rt`‎ بخصائص HttpOnly وSecure وSameSite=Strict.
- التجديد منسق بين الـ tabs بـ Web Locks وBroadcastChannel، وtab واحد فقط يحمل اتصال SSE.

### 5.4 الـ realtime

الـ SSE يحمل **ids وتلميحات فقط**، والواجهة تعيد تحميل البيانات من الـ API. عند انقطاع البث تتحول إلى polling كل 30 ثانية. هذا يحافظ على الصلاحيات لأن كل قراءة تمر بالـ API، وتكلفته عدد requests أكبر (ARCH-21).

### 5.5 الحدود واللغات

- ESLint يمنع الاستيراد بين التطبيقات والوصول الداخلي للحزم.
- أربع لغات مع فحص ICU، ودعم RTL مفروض بقواعد lint تمنع الخصائص الاتجاهية مثل `left` و`right`.
- لا توجد مكتبة state عامة. ثلاثة React contexts تكفي، وهذا اختيار جيد.

### 5.6 الملاحظات

- لا يوجد error reporting ولا web vitals (ARCH-17).
- أكبر ملف هو `frontend/apps/web/components/knowledge/base-detail.tsx` بـ 1,348 سطرًا.
- النشر الحالي ثلاثة Workers للـ preview بلا API خلفها.

---

## 6. معمارية الـ AI

### 6.1 المسار

</div>

```mermaid
flowchart LR
    msg["Inbound message"] --> claim["Claim agent turn"]
    claim --> gate["Gates: mode, agent, plan, quota"]
    gate --> engage["Hold allowance and engage"]
    engage --> sent["Sentiment check"]
    sent -->|"angry"| handoff["Hand off to a person"]
    sent --> window["Recent messages + system prompt"]
    window --> rag["Knowledge retrieval"]
    rag --> llm["OpenAI Responses API, up to 3 rounds"]
    llm -->|"tool calls"| gated["Tool gate: 4 registered tools"]
    gated --> llm
    llm --> ground["Number grounding check"]
    ground --> recheck["Re-check takeover and refusals"]
    recheck --> send["Send with idempotency key"]
```

<div dir="rtl">

الملفات الأساسية: `app/workers/ai_worker.py`، `app/agents/orchestrator.py`، `app/agents/registry.py`، `app/services/retrieval_service.py`، `app/integrations/openai/client.py`.

### 6.2 تقييم كل جزء

| الجزء | الواقع | الحكم |
|---|---|---|
| Provider integration | client داخلي على httpx، `store: false`، ثلاث محاولات، احترام `Retry-After`، وSSRF guard | جيد |
| Model abstraction | النموذج قابل للإعداد لكل agent من قائمة مسموحة، لكن لا يوجد port لمزود آخر | جزئي |
| Prompt management | الـ prompts ثوابت في الكود و`system_prompt` في القاعدة، **بلا version مسجل مع كل رد** | ناقص (ARCH-23) |
| Context construction | نافذة رسائل بالعدد وبميزانية tokens تقديرية (`app/agents/memory.py:93`) | جيد |
| Memory | آخر الرسائل فقط. **لا يوجد conversation summary** رغم وجوده في `claude.md` §21 | ناقص (ARCH-22) |
| Ingestion وchunking وembeddings | نص وMarkdown وPDF وDOCX وXLSX وCSV وHTML. التقسيم حسب بنية المستند بحد 250 token وتداخل 40 (`app/services/chunking.py:64`)، والسؤال مع جوابه قطعة واحدة، وكل صف في CSV وXLSX قطعة. النموذج `text-embedding-3-small` بـ 1,536 بُعدًا (`app/db/models/knowledge.py:63`)، مع آلية لتبديله دون إخفاء المعرفة (`app/services/embedding_switch.py`) | قوي |
| Retrieval | vector + lexical + RRF + diversification + rerank اختياري | قوي |
| Tool calling | 4 أدوات، مع إعادة قراءة الصلاحية وقت التنفيذ وsavepoint وسجل | قوي في التنفيذ، محدود في العدد |
| Guardrails | حد للجولات والاستدعاءات، وفحص الأرقام غير المدعومة، وتصعيد عند الغضب، وإعادة فحص قبل الإرسال | قوي |
| Response validation | رسالة واحدة داخل حد القناة، وfallback مع handoff عند الرد الفارغ | قوي |
| Token tracking | لكل جولة ولكل turn، مع حجز allowance قبل التنفيذ | قوي |
| Cost management | الاستهلاك محكوم بعدد الـ AI turns في الخطة، والـ tokens مسجلة بالنموذج والغرض. **لا أسعار نماذج مخزنة ولا تكلفة تقديرية**، والكود يقول إن ذلك مقصود (`app/platform/platform_analytics.py:14`) | جزئي (ARCH-24) |
| Human approval | لا توجد خطوة موافقة على الرد قبل إرساله. التدخل البشري يكون بتولي المحادثة أو بالـ handoff | مقبول، وهو اختيار منتج |
| Fallback | **لا نموذج بديل ولا مزود بديل، ولا handoff عند تعطل المزود** | ناقص (ARCH-03) |
| Evaluation | 267 سؤالًا على 37 مستندًا، لكن بـ embedding model وهمي | يثبت الآليات لا جودة النموذج |

### 6.3 هل هو Agentic؟

**جزئيًا.** توجد حلقة أدوات حقيقية: النموذج يطلب أداة، والنظام ينفذها ويعيد النتيجة، حتى 3 جولات (`app/agents/orchestrator.py:87`) وبحد 12 استدعاء في الـ turn (`app/agents/orchestrator.py:108`). لكن لا يوجد تخطيط متعدد الخطوات ولا أهداف طويلة ولا تفويض بين agents.

**ليس Multi-Agent:** الدالة `plan_turn` تختار agent واحدًا هو الافتراضي (`app/agents/orchestrator.py:422`). يمكن للشركة إنشاء عدة agents، لكن لا يوجد routing يختار بينها.

### 6.4 الفرق عن مواصفات المشروع

| المطلوب في `claude.md` | الموجود |
|---|---|
| §16: personality، tone، triggers، routing rules، handoff rules، knowledge sources لكل agent | `system_prompt` وإعدادات النموذج والذاكرة و`escalation_sentiment` فقط (`app/db/models/agent.py`) |
| §19: قائمة من 16 أداة | 4 أدوات (`app/agents/registry.py:1020`) |
| §21: conversation summary | غير موجود |
| §17: اختيار الـ agent المناسب | agent افتراضي واحد |

---

## 7. المعمارية المؤسسية ونموذج الأعمال

### 7.1 الهوية والـ tenancy

- `User` هوية عامة، والعلاقة بالشركة عبر `Membership` بدور لكل شركة. لا يوجد `user.tenant_id`.
- الـ workspace النشط داخل الـ token، والعضوية تُقرأ من القاعدة في كل request (`app/api/dependencies.py:332`).
- كل الـ tenants يتشاركون القاعدة وRedis والعمليات: **shared-everything**.
- دورة حياة الـ tenant كاملة: إنشاء، تعليق، حذف مؤجل 30 يومًا، ثم purge لكل جدول (`app/services/workspace_purge_service.py:358`).

### 7.2 الأدوار

| المستوى | الأدوار | كيف تُمنح |
|---|---|---|
| المنصة | `PLATFORM_OWNER`، `PLATFORM_ADMIN` | أمر تشغيلي فقط، ومسجل في الـ audit (`app/platform/roles.py`) |
| الشركة | `TENANT_OWNER`، `TENANT_ADMIN`، `MEMBER` | من داخل التطبيق وبالدعوات |

الفصل بين المستويين سليم في الكود.

### 7.3 الفوترة وحدود الاستخدام

- الخطط والأسعار نسخ versioned لا تُعدَّل بعد نشرها، بـ triggers في القاعدة.
- الحدود مركزية في `EntitlementService` (`app/services/entitlement_service.py:260`) مع حجز ثم خصم.
- مزود الدفع خلف ports، والمنفذ منها `ManualProvider` و`PaymobProvider`.

### 7.4 القواعد والإجراءات

- القواعد مكتوبة في الكود كـ policies وtransition tables، مثل `app/db/models/lead.py:114` و`app/db/models/invoice.py:215`.
- لا يوجد workflow engine ولا policy engine، ولا حاجة لهما الآن.
- الـ audit trail شامل، وقراءة طاقم المنصة لبيانات الشركات مسجلة في نفس الـ transaction (`app/platform/access_audit.py`).

### 7.5 نقاط التكامل المؤسسي

| النقطة | الحالة |
|---|---|
| عقد API موثق بـ OpenAPI | موجود، ويستخدمه حاليًا الـ frontend الخاص بالمشروع |
| API keys لأنظمة الشركات | غير موجودة |
| Webhooks صادرة إلى أنظمة الشركات | غير موجودة |
| SSO بـ SAML أو SCIM | غير موجود. المتاح هو Google OIDC |
| موصلات CRM مثل Salesforce وHubSpot | غير موجودة |

هذه البنود مذكورة في `claude.md` §54 كتوسعات مستقبلية، فلا تُحسب هنا كنقص، لكنها مطلوبة لأي عميل Enterprise.

---

## 8. مصفوفة التصنيف الكاملة

الحالات: `IMPLEMENTED`، `PARTIALLY IMPLEMENTED`، `DOCUMENTED ONLY`، `NOT FOUND`، `UNKNOWN`، `NOT APPLICABLE`.

### 8.1 Application and System

| Category | Architecture / Pattern | Status | Evidence | Confidence |
|---|---|---|---|---|
| Application | Monolithic Architecture | IMPLEMENTED | codebase وimage واحدة: `app/main.py:109`، `app/workers/runner.py:161` | High |
| Application | Modular Monolith | PARTIALLY IMPLEMENTED | domains بالأسماء، و44% من الـ imports بينها عابرة، ولا قواعد مفروضة | High |
| Application | Microservices | NOT FOUND | خدمة backend واحدة | High |
| Application | Distributed Monolith | NOT FOUND | لا نداءات متزامنة بين خدمات منفصلة | High |
| Application | Service-Based Architecture | NOT FOUND | لا خدمات خشنة مستقلة | High |
| Application | SOA | NOT FOUND | لا خدمات ولا service bus | High |
| Application | Serverless | PARTIALLY IMPLEMENTED | نسخ preview للواجهات على Cloudflare Workers فقط: `frontend/apps/web/wrangler.jsonc:6` | High |
| Application | Microkernel | NOT FOUND | لا core بـ plugins محمّلة | High |
| Application | Plugin-Based | PARTIALLY IMPLEMENTED | registries ثابتة داخل العملية: `app/channels/registry.py:116`، `app/agents/registry.py:1013` | High |
| Application | Component-Based | IMPLEMENTED | الـ frontend: `frontend/packages/ui` | High |
| Application | Distributed System | PARTIALLY IMPLEMENTED | عمليات متعددة عبر Redis وPostgreSQL على host واحد | High |
| Application | Hybrid Architecture | IMPLEMENTED | Layered Monolith + message-driven workers + واجهات منفصلة | Medium |

### 8.2 Code Organization

| Category | Architecture / Pattern | Status | Evidence | Confidence |
|---|---|---|---|---|
| Code | Layered | IMPLEMENTED | `app/api`، `app/services`، `app/repositories`، `app/db` | High |
| Code | Three-Tier | IMPLEMENTED | واجهة، ثم API، ثم قاعدة بيانات | High |
| Code | N-Tier | PARTIALLY IMPLEMENTED | nginx وsession tier وAPI وworker وقاعدة، وكلها على host واحد ما عدا الواجهة | Medium |
| Code | Clean Architecture | PARTIALLY IMPLEMENTED | الاتجاه العام للداخل، لكن 85 service تستورد SQLAlchemy | High |
| Code | Hexagonal | PARTIALLY IMPLEMENTED | ports للقنوات والدفع والبريد والتخزين، ولا ports للـ queue أو الـ LLM | High |
| Code | Onion | NOT FOUND | لا domain core مستقل | High |
| Code | Vertical Slice | NOT FOUND | التنظيم حسب الطبقة | High |
| Code | Feature-Based | PARTIALLY IMPLEMENTED | مجلدات الميزات في `frontend/apps/web/components` | High |
| Code | DDD | PARTIALLY IMPLEMENTED | لغة أعمال وقواعد انتقال صريحة، بلا aggregates أو bounded contexts | Medium |
| Code | Package-by-Feature | PARTIALLY IMPLEMENTED | الـ frontend فقط | High |
| Code | Package-by-Layer | IMPLEMENTED | كل ‎`app/`‎ | High |
| Code | MVC | NOT FOUND | routes وservices، بلا views أو controllers بالمعنى المعروف | High |
| Code | MVP | NOT FOUND | — | High |
| Code | MVVM | NOT FOUND | — | High |
| Code | MVI | NOT FOUND | — | High |
| Code | Presentation-Abstraction-Control | NOT FOUND | — | High |
| Code | Component-Based | IMPLEMENTED | React components في ‎`frontend/`‎ | High |

### 8.3 Communication and Distribution

| Category | Architecture / Pattern | Status | Evidence | Confidence |
|---|---|---|---|---|
| Communication | Request-Response | IMPLEMENTED | كل الـ API | High |
| Communication | REST | IMPLEMENTED | 273 route تحت ‎`/api/v1`‎ | High |
| Communication | GraphQL | NOT FOUND | بحث في الكود والـ dependencies | High |
| Communication | gRPC | NOT FOUND | بحث في الكود والـ dependencies | High |
| Communication | WebSockets | NOT FOUND | nginx يمرر الـ upgrade headers (`nginx/nginx.conf:129`) ولا يوجد endpoint | High |
| Communication | Server-Sent Events | IMPLEMENTED | `app/api/v1/events.py:40`، `app/services/realtime.py:125` | High |
| Communication | Event-Driven | PARTIALLY IMPLEMENTED | event log للاستقبال وhints للواجهة، بلا events بين الـ domains | High |
| Communication | Message-Driven | IMPLEMENTED | `app/workers/queue.py` | High |
| Communication | Publish-Subscribe | PARTIALLY IMPLEMENTED | Redis Streams للـ SSE فقط: `app/core/events.py` | High |
| Communication | Message Broker | PARTIALLY IMPLEMENTED | Redis lists كـ queue، بلا broker متخصص | High |
| Communication | Event Sourcing | NOT FOUND | الـ event log للـ idempotency، والحالة في الجداول | High |
| Communication | CQRS | NOT FOUND | نفس الـ models للقراءة والكتابة | High |
| Communication | CQRS with Event Sourcing | NOT FOUND | — | High |
| Communication | Choreography | PARTIALLY IMPLEMENTED | workers مستقلة تتفاعل مع حالة الجداول | Medium |
| Communication | Orchestration | IMPLEMENTED | `app/agents/orchestrator.py:435`، `app/services/messaging_service.py:986` | High |
| Communication | API Gateway | NOT FOUND | nginx reverse proxy فقط | High |
| Communication | Backend for Frontend | PARTIALLY IMPLEMENTED | للجلسة فقط: `frontend/apps/web/lib/server/session-handlers.ts:516` | High |
| Communication | Saga | NOT FOUND | state machines محلية مع reconciliation | High |
| Communication | Transactional Outbox | PARTIALLY IMPLEMENTED | كامل للبريد (ADR-042)، وغير موجود للـ agent jobs | High |
| Communication | Sidecar | NOT FOUND | — | High |
| Communication | Ambassador | NOT FOUND | — | High |
| Communication | Service Mesh | NOT FOUND | — | High |
| Communication | Mediator | NOT FOUND | — | High |
| Communication | Strangler Fig | PARTIALLY IMPLEMENTED | parallel change على مستوى البيانات في migration 0082 (`alembic/versions/20260929_0082_channel_foundation.py`) | Medium |

### 8.4 Data

| Category | Architecture / Pattern | Status | Evidence | Confidence |
|---|---|---|---|---|
| Data | Centralized Database | IMPLEMENTED | PostgreSQL واحدة | High |
| Data | Shared Database | IMPLEMENTED | `api` و`worker` على نفس القاعدة | High |
| Data | Database per Service | NOT FOUND | — | High |
| Data | Database per Tenant | NOT FOUND | — | High |
| Data | Schema per Tenant | NOT FOUND | — | High |
| Data | Shared-Schema Multi-Tenancy | IMPLEMENTED | 55 جدولًا بـ `tenant_id`: `app/db/base.py:102` | High |
| Data | Row-Level Security | DOCUMENTED ONLY | تصميم مؤجل في ADR-185 | High |
| Data | Polyglot Persistence | PARTIALLY IMPLEMENTED | PostgreSQL وRedis وobject storage اختياري | High |
| Data | CQRS Data Architecture | NOT FOUND | التحليلات من نفس الجداول | High |
| Data | Event Sourcing | NOT FOUND | — | High |
| Data | Data Lake | NOT FOUND | — | High |
| Data | Data Warehouse | NOT FOUND | — | High |
| Data | Lakehouse | NOT FOUND | — | High |
| Data | Lambda Architecture | NOT FOUND | — | High |
| Data | Kappa Architecture | NOT FOUND | — | High |
| Data | Data Mesh | NOT FOUND | — | High |
| Data | Data Fabric | NOT FOUND | — | High |
| Data | Sharding | NOT FOUND | — | High |
| Data | Replication | NOT FOUND | لا read replica | High |
| Data | Partitioning | DOCUMENTED ONLY | ADR-186 يحدد متى يُنفذ | High |

### 8.5 Cloud and Deployment

| Category | Architecture / Pattern | Status | Evidence | Confidence |
|---|---|---|---|---|
| Deployment | Traditional Server | PARTIALLY IMPLEMENTED | مسار نشر إلى host واحد عبر SSH، ولم ينجح بعد | High |
| Deployment | Cloud-Native | PARTIALLY IMPLEMENTED | containers وhealth checks وإعدادات بيئية، بلا orchestrator أو خدمات مُدارة | High |
| Deployment | Serverless | PARTIALLY IMPLEMENTED | واجهات preview فقط | High |
| Deployment | Container-Based | IMPLEMENTED | `Dockerfile`، `docker-compose.prod.yml` | High |
| Deployment | Kubernetes | NOT FOUND | لا manifests ولا Helm | High |
| Deployment | Single-Cloud | UNKNOWN | لم يُحدد مزود للـ backend | High |
| Deployment | Multi-Cloud | NOT FOUND | — | High |
| Deployment | Hybrid Cloud | NOT FOUND | — | High |
| Deployment | Edge Computing | PARTIALLY IMPLEMENTED | واجهات preview على Cloudflare Workers | High |
| Deployment | High Availability | NOT FOUND | نسختان على نفس الـ host | High |
| Deployment | Fault-Tolerant | PARTIALLY IMPLEMENTED | leases وrestart على مستوى العملية، لا الـ host | High |
| Deployment | Active-Active | NOT FOUND | نسخ الـ API على host واحد لا تُحسب | High |
| Deployment | Active-Passive | NOT FOUND | — | High |
| Deployment | Multi-Region | NOT FOUND | — | High |
| Deployment | Immutable Infrastructure | PARTIALLY IMPLEMENTED | images بالـ digest، والـ host نفسه يُعدَّل يدويًا | High |
| Deployment | Infrastructure as Code | PARTIALLY IMPLEMENTED | Compose فقط، بلا Terraform | High |

### 8.6 Frontend

| Category | Architecture / Pattern | Status | Evidence | Confidence |
|---|---|---|---|---|
| Frontend | SPA | PARTIALLY IMPLEMENTED | تنقل وبيانات من المتصفح داخل shell من Next | High |
| Frontend | MPA | IMPLEMENTED | `frontend/apps/marketing` | High |
| Frontend | SSR | PARTIALLY IMPLEMENTED | الـ shell فقط، بلا بيانات أعمال | High |
| Frontend | CSR | IMPLEMENTED | TanStack Query من المتصفح | High |
| Frontend | SSG | IMPLEMENTED | Astro في `apps/marketing` | High |
| Frontend | ISR | NOT FOUND | — | High |
| Frontend | Hybrid Rendering | IMPLEMENTED | server shell + client data | High |
| Frontend | Micro Frontends | NOT FOUND | ثلاثة تطبيقات غير مركبة في صفحة واحدة | High |
| Frontend | Component-Driven | IMPLEMENTED | Storybook و`packages/ui` | High |
| Frontend | Atomic Design | PARTIALLY IMPLEMENTED | مستويان فقط: `primitives` و`composites` | Medium |
| Frontend | Headless Frontend | IMPLEMENTED | API-first وواجهة منفصلة تمامًا | Medium |
| Frontend | Jamstack | PARTIALLY IMPLEMENTED | `apps/marketing` فقط | Medium |
| Frontend | Islands | NOT FOUND | Astro بلا ‎`client:`‎ directives | High |
| Frontend | Module Federation | NOT FOUND | — | High |

### 8.7 AI

| Category | Architecture / Pattern | Status | Evidence | Confidence |
|---|---|---|---|---|
| AI | RAG | IMPLEMENTED | `app/services/retrieval_service.py:348` | High |
| AI | Agentic | PARTIALLY IMPLEMENTED | حلقة أدوات محدودة بلا تخطيط | High |
| AI | Multi-Agent | NOT FOUND | `app/agents/orchestrator.py:422` يختار agent واحدًا | High |
| AI | AI Pipeline | IMPLEMENTED | extract ثم chunk ثم embed ثم publish: `app/services/document_indexing.py` | High |
| AI | Model Gateway | NOT FOUND | client مباشر لمزود واحد | High |
| AI | LLM Orchestration | IMPLEMENTED | `app/agents/orchestrator.py:514` | High |
| AI | Retrieval-Based | IMPLEMENTED | نفس مسار الـ RAG | High |
| AI | Hybrid RAG | IMPLEMENTED | vector + lexical + RRF | High |
| AI | GraphRAG | NOT FOUND | — | High |
| AI | Human-in-the-Loop | IMPLEMENTED | وضع `HUMAN` وhandoff: `app/services/inbox_service.py:445` | High |
| AI | Model Serving | NOT FOUND | النماذج مستضافة عند OpenAI | High |
| AI | Feature Store | NOT FOUND | — | High |
| AI | Batch Processing | PARTIALLY IMPLEMENTED | الفهرسة في الخلفية، بلا batch inference | Medium |
| AI | Stream Processing | NOT FOUND | الرد يُنتظر كاملًا، بلا token streaming | High |

### 8.8 Enterprise and Business

| Category | Architecture / Pattern | Status | Evidence | Confidence |
|---|---|---|---|---|
| Enterprise | Enterprise Architecture | PARTIALLY IMPLEMENTED | audit وRBAC وفوترة، بلا SSO مؤسسي | Medium |
| Enterprise | Domain-Driven Architecture | PARTIALLY IMPLEMENTED | راجع القسم 4 | Medium |
| Enterprise | Multi-Tenant | IMPLEMENTED | `app/repositories/base.py:60` | High |
| Enterprise | Multi-Instance | NOT FOUND | — | High |
| Enterprise | Shared-Nothing | NOT FOUND | — | High |
| Enterprise | Shared-Everything | IMPLEMENTED | قاعدة وRedis وعمليات مشتركة | High |
| Enterprise | Workflow-Based | PARTIALLY IMPLEMENTED | state machines وworkers، بلا engine | High |
| Enterprise | Process-Driven | PARTIALLY IMPLEMENTED | دورات الفوترة والحملات | Medium |
| Enterprise | Rules-Based | PARTIALLY IMPLEMENTED | entitlements، تصعيد المشاعر، quiet hours | Medium |
| Enterprise | Policy-Based | PARTIALLY IMPLEMENTED | `app/channels/policy.py:303` | High |
| Enterprise | RBAC | IMPLEMENTED | `app/api/dependencies.py:1009` | High |
| Enterprise | ABAC | PARTIALLY IMPLEMENTED | قرارات بملكية المورد وحالة الشركة والخطة | Medium |
| Enterprise | PBAC | NOT FOUND | لا policies معلنة ولا policy engine | High |

### 8.9 Reliability

| Category | Architecture / Pattern | Status | Evidence | Confidence |
|---|---|---|---|---|
| Reliability | Circuit Breaker | NOT FOUND | بحث في الكود | High |
| Reliability | Retry | IMPLEMENTED | `app/workers/retry.py:93`، `app/integrations/openai/client.py:91` | High |
| Reliability | Exponential Backoff | IMPLEMENTED | `app/workers/retry.py:247` | High |
| Reliability | Bulkhead | PARTIALLY IMPLEMENTED | حدود محلية مثل `app/services/extraction.py:96`، بلا فصل للـ pools | High |
| Reliability | Timeout | IMPLEMENTED | DB وRedis وHTTP وrequest | High |
| Reliability | Rate Limiting | PARTIALLY IMPLEMENTED | 184 من 273 route | High |
| Reliability | Load Balancing | PARTIALLY IMPLEMENTED | nginx على نسختين في نفس الـ host | High |
| Reliability | Health Check | IMPLEMENTED | `app/api/health.py` | High |
| Reliability | Failover | NOT FOUND | — | High |
| Reliability | Backpressure | PARTIALLY IMPLEMENTED | SSE queue محدودة (`app/services/realtime.py:113`)، ولا حد للـ pending queue | High |
| Reliability | Idempotency | IMPLEMENTED | event log ومفاتيح إرسال وunique constraints | High |
| Reliability | Transactional Outbox | PARTIALLY IMPLEMENTED | للبريد | High |
| Reliability | Dead Letter Queue | IMPLEMENTED | `app/workers/queue.py:124` | High |
| Reliability | Graceful Degradation | PARTIALLY IMPLEMENTED | جيد مع Redis والـ RAG، وناقص مع تعطل الـ AI | High |
| Reliability | Fault Isolation | PARTIALLY IMPLEMENTED | savepoint لكل event، لكن كل الـ workers في عملية واحدة | High |
| Reliability | Disaster Recovery | PARTIALLY IMPLEMENTED | drills على بيانات صناعية، وWAL archiving غير مفعّل | High |
| Reliability | Backup and Restore | IMPLEMENTED | `scripts/backup_postgres.sh`، `docs/BACKUP.md`، ولم يعمل في إنتاج | Medium |
| Reliability | Distributed Tracing | PARTIALLY IMPLEMENTED | `app/core/tracing.py`، ومغلق افتراضيًا | High |
| Reliability | Structured Logging | IMPLEMENTED | `app/core/logging.py` | High |

### 8.10 Security

| Category | Architecture / Pattern | Status | Evidence | Confidence |
|---|---|---|---|---|
| Security | Zero Trust | PARTIALLY IMPLEMENTED | تحقق متكرر داخل التطبيق، وشبكة داخلية مسطحة | Medium |
| Security | Defense in Depth | PARTIALLY IMPLEMENTED | طبقات كثيرة، والناقص RLS وMFA | High |
| Security | Identity-Centric Security | IMPLEMENTED | User ثم Membership ثم Tenant | High |
| Security | RBAC | IMPLEMENTED | `app/api/dependencies.py:1009`، `app/api/dependencies.py:1062` | High |
| Security | ABAC | PARTIALLY IMPLEMENTED | كما في 8.8 | Medium |
| Security | PBAC | NOT FOUND | كما في 8.8 | High |
| Security | Federated Identity | IMPLEMENTED | Google OIDC مع PKCE، بلا SAML | High |
| Security | API Security | IMPLEMENTED | JWT، تحقق العضوية، schemas، حدود الحجم | High |
| Security | Secrets Management | PARTIALLY IMPLEMENTED | environment variables مقسمة لكل عملية، بلا secret manager | High |
| Security | Network Segmentation | NOT FOUND | شبكة bridge واحدة: `docker-compose.prod.yml:836` | High |
| Security | Tenant Isolation | IMPLEMENTED | على مستوى التطبيق فقط | High |
| Security | Authentication | IMPLEMENTED | بلا MFA | High |
| Security | Authorization | IMPLEMENTED | server-side في كل route محمية | High |

---

## 9. الخلاصة المعمارية

1. الشكل صحيح للمنتج، ولا يحتاج إلى استبدال.
2. الفرق بين "المعمارية المكتوبة" و"المنفذة" محصور في: SQL خارج الـ repositories، وملكية الـ transactions، واتجاه الـ queue، وعدم وجود فرض آلي.
3. أهم استثمار معماري هو **جعل حدود الـ domains مرئية ومفروضة**، قبل أن تكبر الفرق أو القنوات.

</div>
