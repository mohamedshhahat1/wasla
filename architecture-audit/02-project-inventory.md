<div dir="rtl">

# 02 — الجرد التقني للمشروع

هذا المستند يصف **ما هو موجود فعلًا** في الـ repository عند commit `dd51ea3`. التحليل والحكم على الجودة في المستندات التالية. وسوم الأدلة معرّفة في [01-executive-summary.md](01-executive-summary.md#9-وسوم-الأدلة-المستخدمة-في-كل-المستندات).

---

## 1. ما فُحص وما لم يُفحص

### 1.1 ما فُحص

| المجال | كيف فُحص |
|---|---|
| بنية الـ repository والتاريخ | `git ls-files`، و`git log`، ومقارنة الـ branches |
| اعتماديات backend | تحليل AST لكل الـ 424 وحدة: imports عادية، وداخل الدوال، و`TYPE_CHECKING` |
| طبقات الكود | حصر كل import يعبر الطبقات بالملف والسطر |
| SQL والـ transactions | حصر آلي للـ statements والـ commits والـ savepoints والـ locks |
| قاعدة البيانات | قراءة metadata الخاصة بـ SQLAlchemy لكل الجداول والمفاتيح والـ indexes، مع قراءة migrations مختارة |
| الـ API | بناء التطبيق الفعلي بـ ‎`create_app()`‎ وحصر الـ routes والصلاحيات والـ rate limits من الكائن نفسه |
| مسار الرسالة والـ AI والـ RAG | قراءة تنفيذية من الـ webhook حتى الإرسال |
| الـ workers والـ queues | قراءة كاملة لـ `app/workers/queue.py` و`ai_worker.py` و`runner.py` ووحدات الاسترداد |
| الأمن | authentication، sessions، OAuth، التشفير، الـ webhooks، الـ SSRF guard، صلاحيات قاعدة البيانات |
| الـ frontend | الـ routes، والـ session tier، وجلب البيانات، والـ realtime، وقواعد ESLint |
| النشر | Dockerfiles، وملفات Compose، وnginx، والـ workflows، وdocs النشر والنسخ الاحتياطي، وحالة GitHub الفعلية |

### 1.2 ما لم يُفحص، أو فُحص جزئيًا

- لم تُقرأ **كل** الأسطر: قُرئت المسارات الحرجة كاملة، والباقي بالتحليل الآلي والعينات.
- لم تُشغَّل الاختبارات أو الـ migrations أو الـ builds.
- لم تُراجع كل الـ migrations الـ 143 واحدة واحدة، بل عينة مرتبطة بالـ tenancy والفوترة والقنوات.
- لم تُراجع كل اختبارات الـ frontend ولا كل شاشاته.
- لم تُفحص إعدادات Meta أو OpenAI أو Paymob أو Resend أو Cloudflare نفسها.
- لا توجد بيئة منشورة يمكن فحصها.

---

## 2. الـ repository

| البند | القيمة | الدليل |
|---|---|---|
| الـ branch المفحوص | `worktree-billing-google-auth` عند `dd51ea3`، ومطابق لـ origin | تشغيل |
| الـ default branch | `main` عند ‎`8e3a1ba`‎ بتاريخ 2026-08-25 | تشغيل |
| الفرق | الـ branch الحالي متقدم 1005 commits، و`main` فيه commit واحد غير موجود هنا | تشغيل |
| الرؤية | الـ repository **عام (public)** على GitHub، و`main` غير محمي | تشغيل |
| الملفات | 1,903 ملفات متتبَّعة: 1,193 Python، 214 TypeScript، 193 TSX، 98 Markdown | تشغيل |

المجلدات الرئيسية:

| المجلد | الدور |
|---|---|
| ‎`app/`‎ | الـ backend كله: API والـ workers والأوامر التشغيلية |
| ‎`alembic/`‎ | الـ migrations، وعددها 143 |
| ‎`tests/`‎ | ‎`unit/`‎، ‎`integration/`‎، ‎`e2e/`‎، ‎`real_provider/`‎ |
| ‎`frontend/`‎ | pnpm monorepo: ثلاثة تطبيقات وحزم مشتركة |
| ‎`scripts/`‎ | نسخ احتياطي واستعادة، وتجهيز أدوار قاعدة البيانات، وفحوص، وأدوات CI |
| ‎`deploy/`‎ | Prometheus وAlertmanager وsystemd timer للنسخ الاحتياطي |
| ‎`nginx/`‎ | إعداد الـ reverse proxy |
| ‎`docs/`‎ | وثائق كل subsystem والـ runbook |
| ‎`.github/workflows/`‎ | `ci.yml`، `frontend.yml`، `security.yml`، `deploy.yml` |

---

## 3. اللغات والأطر

### 3.1 Backend

| التقنية | الاستخدام |
|---|---|
| Python 3.12 | لغة الـ backend |
| FastAPI 0.141.1 وStarlette وPydantic v2 | طبقة HTTP والـ schemas والإعدادات |
| SQLAlchemy 2.0.52 (async) وasyncpg | الوصول لقاعدة البيانات |
| Alembic | الـ migrations |
| PostgreSQL 16 وpgvector | البيانات والـ vector search (HNSW) |
| Redis 7 وredis-py 5.3.1 | queues، cache، rate limiting، denylist، SSE streams |
| httpx | كل الاتصالات الخارجية |
| PyJWT وargon2 وcryptography | tokens وكلمات المرور وتشفير AES-256-GCM |
| OpenTelemetry | tracing، ومغلق افتراضيًا |
| pypdf وopenpyxl وpython-docx | استخراج نص المستندات داخل child processes |

**ملاحظة:** لا يستخدم المشروع مكتبة `openai` ولا `boto3`. الـ client الخاص بـ OpenAI Responses API مكتوب داخليًا في `app/integrations/openai/client.py`، والـ object storage في `app/core/object_store.py`.

### 3.2 Frontend

| التقنية | الاستخدام |
|---|---|
| pnpm workspaces وturbo 2.11.10 وTypeScript 5.9.3 | إدارة الـ monorepo |
| Next.js 16.4.5 وReact 19.3.1 | `apps/web` و`apps/console` |
| Astro 7.4.7 | `apps/marketing`، موقع static |
| TanStack Query 5.107.1 | server state في المتصفح |
| next-intl 4.14.9 | أربع لغات: en، ar، fr، tr |
| react-hook-form وzod وTailwind 4 | النماذج والتحقق والتنسيق |
| OpenNext على Cloudflare Workers | نسخ preview فقط |
| Storybook وPlaywright وVitest | اختبارات الواجهة |

---

## 4. التطبيقات القابلة للتشغيل ونقاط الدخول

| التطبيق | نقطة الدخول | الحالة |
|---|---|---|
| API | `python -m app.serve`، ويبني التطبيق بـ `app.main:create_app` (`app/main.py:109`) | منفذ |
| Worker | `app/workers/runner.py`، يشغّل كل الأنواع أو ما يحدده `WORKER_KINDS` | منفذ |
| Migrate | خدمة Compose لمرة واحدة: Alembic ثم `scripts/db_preflight.py` ثم تجهيز الأدوار | منفذ |
| Backup | Compose profile مع systemd timer | منفذ، ولم يعمل في إنتاج |
| أوامر المشغّل | `app/workers/queues.py`، `app/platform/roles.py`، ووحدات إصلاح مختارة | منفذ |
| `apps/web` | Next.js | منفذ حتى مرحلة FE-8 وEmbedded Signup |
| `apps/console` | Next.js | **هيكل فقط:** صفحة رئيسية وصفحات اختبار وأخطاء |
| `apps/marketing` | Astro | هيكل أولي منشور كـ preview |

**عدد الوحدات القابلة للنشر المستقل:** واحدة في الـ backend (image واحدة بأدوار مختلفة)، وثلاث في الـ frontend.

---

## 5. الـ backend بالأرقام

### 5.1 الطبقات

| الطبقة | ملفات | أسطر كود | classes | functions |
|---|---|---|---|---|
| `services` | 124 | 33,778 | 283 | 1,395 |
| `repositories` | 41 | 8,629 | 129 | 606 |
| `db` | 50 | 7,791 | 172 | 147 |
| `api` | 42 | 7,339 | 8 | 412 |
| `core` | 36 | 5,861 | 79 | 411 |
| `workers` | 26 | 5,691 | 45 | 257 |
| `integrations` | 32 | 5,404 | 95 | 292 |
| `schemas` | 38 | 5,186 | 339 | 169 |
| `platform` | 16 | 4,275 | 21 | 166 |
| `agents` | 7 | 2,147 | 15 | 77 |
| `channels` | 9 | 828 | 57 | 51 |

"أسطر كود" لا تشمل التعليقات والـ docstrings. الإجمالي الكامل 140,631 سطرًا، أي أن نحو 38% من الأسطر تعليقات وdocstrings وأسطر فارغة.

### 5.2 حجم كل domain

تقسيم الوحدات على الـ domains تم **بأسماء الملفات** في هذا التدقيق، لأن الكود نفسه لا يعلن الـ domains.

| الـ domain | وحدات | أسطر كود |
|---|---|---|
| billing وentitlements | 74 | 20,577 |
| مشترك (`core` وما لا ينتمي لـ domain) | 77 | 10,479 |
| channels وWhatsApp | 51 | 9,148 |
| campaigns | 26 | 8,282 |
| knowledge وRAG | 29 | 7,984 |
| ai وagents | 26 | 5,699 |
| identity | 33 | 4,468 |
| conversations | 9 | 4,124 |
| follow-ups | 13 | 3,146 |
| crm | 16 | 3,097 |
| usage وanalytics | 15 | 2,292 |
| media | 16 | 2,274 |
| email | 13 | 2,199 |
| workspace | 10 | 1,564 |
| platform | 12 | 1,256 |
| realtime | 4 | 544 |

الملاحظة الأهم: **الفوترة أكبر domain في النظام**، وحجمها أكثر من ثلاثة أضعاف كود الـ agents.

### 5.3 أكبر الملفات

| الملف | الأسطر |
|---|---|
| `app/services/campaign_service.py` | 3,890 |
| `app/core/telemetry.py` | 2,293 |
| `app/core/config.py` | 1,864 |
| `app/agents/orchestrator.py` | 1,697 |
| `app/services/follow_up_service.py` | 1,674 |
| `app/repositories/knowledge_repository.py` | 1,622 |
| `app/integrations/billing/paymob.py` | 1,598 |
| `app/services/messaging_service.py` | 1,516 |
| `app/services/checkout_service.py` | 1,394 |

---

## 6. قاعدة البيانات

| البند | القيمة |
|---|---|
| الجداول | 70 |
| جداول تحمل `tenant_id` | 55، منها 5 الحقل فيها nullable |
| جداول بلا `tenant_id` | 15، وهي جداول منصة أو هوية أو تسعير |
| Foreign keys | 190، منها 58 composite |
| Indexes | 233 |
| Unique constraints | 77 |
| Check constraints | 122 |
| أعرض الجداول | `whatsapp_accounts` (38 عمودًا)، `campaigns` (37)، `messages` (34) |
| RLS / partitioning / read replica | لا يوجد أي منها |

الجداول التي بلا `tenant_id`: `email_suppressions`، `tenants`، `whatsapp_business_portfolios`، `users`، `email_verification_challenges`، `password_reset_tokens`، `plan_versions`، `user_identities`، `whatsapp_rate_cards`، `plan_prices`، `plan_version_migrations`، `topup_product_plans`، `whatsapp_rate_card_markets`، `whatsapp_rate_card_rates`، `payment_events`.

الجداول التي يقبل فيها `tenant_id` قيمة NULL: `plans`، `audit_logs`، `email_messages`، `topup_products`، `billing_incidents`.

التحليل الكامل في [04-system-design-analysis.md](04-system-design-analysis.md#4-معمارية-البيانات).

---

## 7. الـ API

حُصرت الـ routes من كائن التطبيق نفسه، وليس من البحث في النصوص.

| الفئة | العدد |
|---|---|
| إجمالي الـ routes | 273 |
| مرتبطة بـ workspace | 165 |
| ‎`/platform/*`‎ | 74 |
| للمستخدم فقط دون workspace | 15 |
| بلا user session | 19 |

الـ routes بلا user session: `GET /health` و‎`/health/live`‎ و‎`/health/ready`‎ و‎`/metrics`‎ و‎`/timezones`‎ و‎`/events/stream`‎ (بـ ticket)، والـ webhooks (WhatsApp GET وPOST، وemail، وpaymob)، و`POST /invitations/accept`، ومسارات ‎`/auth`‎ الثمانية الخاصة بالتسجيل والدخول والتجديد وكلمة المرور وGoogle.

**الصلاحيات داخل الـ workspace routes:** 80 لأي عضو، و62 لـ admin أو owner، و23 للـ owner فقط.

**Rate limiting:** 184 route محدودة، و89 غير محدودة، منها كل الـ 74 الخاصة بـ ‎`/platform/*`‎. راجع ARCH-08 في [06-security-assessment.md](06-security-assessment.md).

الإصدار الوحيد هو ‎`/api/v1`‎، والعقد محفوظ في `frontend/packages/api-client/openapi.json` ويُولَّد منه client الواجهة. اختبار في الـ backend يكشف أي اختلاف بين العقد والـ API الفعلي (`tests/unit/test_openapi_export.py:74`)، وخطوة في ‎`.github/workflows/frontend.yml`‎ تكشف أي اختلاف بين العقد والـ client.

**الـ middleware** من الخارج إلى الداخل (`app/main.py:147` وما بعدها): CORS، ثم حد حجم الطلب، ثم مهلة الطلب، ثم سياق الطلب و`request_id`، ثم security headers، ثم tracing، ثم metrics. بعدها تعمل الـ dependencies الخاصة بالمصادقة والصلاحيات والـ rate limiting في كل route.

تفاصيل المصادقة والجلسات والصلاحيات في [06-security-assessment.md](06-security-assessment.md#4-الهوية-والجلسات).

---

## 8. الـ workers والـ queues

### 8.1 الأنواع

يوجد 13 نوعًا معرّفة في `ALL_KINDS` (`app/workers/runner.py:111`). كلها تعمل افتراضيًا **في عملية واحدة وevent loop واحد** عبر `asyncio.gather` (`app/workers/runner.py:254`)، ويمكن اختيار جزء منها بـ `WORKER_KINDS` (`app/workers/runner.py:127`).

| النوع | طريقة العمل | ملاحظات |
|---|---|---|
| agent | Redis queue `agent:jobs` | turn واحد في كل مرة لكل عملية |
| media | Redis queue `media:understanding` | تحميل وفهم الوسائط، ومعه MediaRecoveryWorker كل 60 ثانية |
| ingestion | Redis queue `knowledge:ingestion` | فهرسة المستندات |
| campaign | polling كل 15 ثانية وlease مدته 300 ثانية | الحملات في الدورة الواحدة بالتتابع |
| follow_up | polling كل 30 ثانية وlease مدته 300 ثانية | |
| billing | polling كل 600 ثانية | |
| email | outbox في PostgreSQL | backoff من 30 ثانية حتى ساعة |
| recovery | استرداد الـ jobs التي انتهت reservation الخاصة بها | |
| inbound_recovery | كل 60 ثانية، دفعات من 100 | events عمرها أكثر من 300 ثانية |
| ingestion_recovery | كل 60 ثانية، دفعات من 100 | |
| retention وpurge | مرة يوميًا | |
| uploads | كل 300 ثانية | استرداد الـ uploads غير المكتملة |
| onboarding | كل 30 ثانية | مزامنة WhatsApp Embedded Signup. ليس نوعًا مستقلًا، بل يعمل مع `inbound_recovery` (`app/workers/runner.py:211`) |

### 8.2 الـ queue نفسها

مكتوبة داخليًا في `app/workers/queue.py` فوق Redis lists وsorted sets: `pending` و`inflight` و`delayed` و`reservations` و`failed`. تدعم leases، وtagging للمرحلة (`RESERVED` ثم `ENGAGED`)، وretry بـ backoff، وdead letter بحد أقصى 1,000 سجل (`app/workers/queue.py:124`).

---

## 9. استخدامات Redis

| الاستخدام | هل فقدانه مهم؟ |
|---|---|
| الـ queues الثلاث | نعم، راجع ARCH-02 |
| refresh-token denylist والـ single-use tokens | نعم، تمنع إعادة استخدام token مُلغى |
| rate limiting | لا، يعود للصفر |
| SSE tickets وstreams | لا، الواجهة تعيد التحميل |
| OAuth state | لا، يُعاد الدخول |
| query embedding cache | لا، يُعاد الحساب |
| عدادات metrics وheartbeat | لا |

---

## 10. التكاملات الخارجية

| الجهة | الموقع | الغرض |
|---|---|---|
| Meta WhatsApp Cloud API | ‎`app/integrations/whatsapp/`‎ و‎`app/integrations/meta/`‎ | استقبال وإرسال، قوالب، Embedded Signup |
| OpenAI Responses وEmbeddings والتحويل الصوتي | ‎`app/integrations/openai/`‎ | الـ agents والـ RAG والصوت والصور |
| Paymob | `app/integrations/billing/paymob.py` | الدفع والتجديد والاسترداد |
| Resend | `app/integrations/email/resend.py` | البريد |
| Google OIDC | ‎`app/integrations/google/`‎ | تسجيل الدخول |
| S3-compatible storage | `app/core/object_store.py` | الوسائط والنسخ الاحتياطي، اختياري |
| Slack | Alertmanager | تنبيهات |

---

## 11. الإعدادات

- كل الإعدادات في class واحد: `Settings` (`app/core/config.py:372`، نحو 1,474 سطرًا) بـ Pydantic Settings.
- التحقق عند الإقلاع في ‎`_validate_hardening`‎ (`app/core/config.py:1546`) يرفض القيم غير الآمنة في الإنتاج.
- القيم المهمة الافتراضية: pool قاعدة البيانات 5 + 10 إضافية (`app/core/config.py:455`)، و20 اتصال Redis (`app/core/config.py:476`)، وstatement timeout مدته 30 ثانية (`app/core/config.py:470`)، ونموذج `gpt-4.1-mini` (`app/core/config.py:481`)، وtracing مغلق (`app/core/config.py:423`).
- **لا يوجد إعداد لعدد الـ AI turns المتوازية** داخل الـ worker.

---

## 12. البنية التحتية

| البند | الحالة |
|---|---|
| Dockerfile متعدد المراحل بمستخدم غير root | موجود |
| `docker-compose.yml` و`docker-compose.prod.yml` و`docker-compose.e2e.yml` | موجودة |
| خدمات الإنتاج في Compose | postgres، redis، migrate، api ×2، worker ×2، nginx، prometheus، alertmanager، backup |
| nginx | reverse proxy، وكتلة TLS معلّقة (commented) |
| Kubernetes / Helm / Terraform | **غير موجودة** |
| CDN للـ API | غير موجود |
| Load balancer خارجي | غير موجود؛ nginx يوزّع على نسختي الـ API |

---

## 13. الـ CI/CD

| الـ workflow | المحتوى | الحالة عند التدقيق |
|---|---|---|
| `ci.yml` | ruff، black، mypy، اختبارات على 7 أجزاء بـ schema من الـ models و5 أجزاء بـ schema من الـ migrations، فحص الـ migrations صعودًا ونزولًا، اختبار الـ alert rules، بناء Docker، والتغطية | أخضر على `dd51ea3` |
| `frontend.yml` | lint وtypes وtests وi18n وbuild وaccessibility وE2E | أخضر على ‎`272d707`‎ |
| `security.yml` | اختبارات أمن الدخول، pip-audit، gitleaks، Trivy | **فاشل**: 18 من 19 تشغيلًا مجدولًا على `main` ضمن آخر 40 تشغيلًا، وآخر تشغيل على الـ branch الفعلي فشل أيضًا |
| `deploy.yml` | بناء ونشر الـ image ثم SSH إلى الـ host | عمل مرتين (2026-08-23 و2026-08-25) و**فشل فيهما** |

---

## 14. الاختبارات

| البند | الواقع | التحقق |
|---|---|---|
| الـ backend | 5,831 test function: 2,166 في `tests/unit`، و3,645 في `tests/integration`، و9 في `tests/e2e`، و11 اختيارية في `tests/real_provider` | تشغيل (عدّ آلي) |
| البيئة في الـ CI | PostgreSQL 16 مع pgvector وRedis 7 حقيقيان، والمزودون الخارجيون fakes مثل `tests/fakes.py` و`tests/channel_fakes.py` و`tests/fake_embeddings.py` | كود |
| التقسيم | 7 أجزاء بـ schema من الـ models و5 أجزاء بـ schema من الـ migrations، وjob أخير يتأكد أن كل اختبار عمل مرة واحدة بالضبط (‎`.github/workflows/ci.yml:695`‎) | كود |
| تغطية الـ backend | **92%** من 43,396 statement في آخر تشغيل CI على `dd51ea3`. 39 ملفًا من 424 تحت 80% | تشغيل (سجل GitHub) |
| تغطية أهم الوحدات | `app/services/messaging_service.py` 97%، و`app/workers/ai_worker.py` 97%، و`app/workers/queue.py` 96%، و`app/agents/orchestrator.py` 94%، و`app/services/campaign_service.py` 83% | تشغيل (سجل GitHub) |
| الـ frontend | 590 حالة Vitest، و170 اختبار Playwright على Chromium وFirefox وWebKit بمقاسي desktop وphone، مع فحص accessibility | كود |

**ملاحظات:**

- أقل الملفات تغطية تعمل في عملية فرعية أو كأمر تشغيلي، مثل `app/services/pdf_extract_child.py` (0%) و`app/workers/health.py` (0%) و`app/platform/roles.py` (39%). استخراج الـ PDF له اختبارات فعلًا، والأرجح أن القياس لا يشمل العمليات الفرعية.
- لا يوجد حد أدنى مفروض للتغطية، ولا قياس تغطية في الـ frontend.
- لا يوجد load test، ولا يعمل في الـ CI أي اختبار مع Meta أو OpenAI الحقيقيين.
- اختبارات الأعطال مفصلة في [07-reliability-assessment.md](07-reliability-assessment.md#6-الاختبارات-الموجودة-للفشل).

---

## 15. الـ observability

- Structured logging مع request id، وredaction بأسماء الحقول (`app/core/logging.py:33`).
- ‎`/metrics`‎ بصيغة Prometheus، و91 alert rule في `deploy/monitoring/alerts.yml` مع اختبارات.
- OpenTelemetry موجود ومغلق افتراضيًا.
- ‎`/health`‎ و‎`/health/live`‎ و‎`/health/ready`‎ (`app/api/health.py`).
- **الـ frontend بلا error reporting ولا web vitals.**

---

## 16. الوثائق

- `DECISIONS.md`: 8,693 سطرًا و227 عنوان ADR (201 رقمًا مختلفًا، والباقي تعديلات عليها)، حتى ADR-204.
- `ARCHITECTURE.md` (960 سطرًا)، و25 وثيقة في ‎`docs/`‎ منها `docs/RUNBOOK.md` (2,712 سطرًا).
- الوثائق مفيدة ودقيقة في معظمها، مع مواضع لم تعد تطابق الكود، وهي مجموعة في ARCH-30 في [08-technical-debt.md](08-technical-debt.md).

---

## 17. الواجهات والتجريدات المشتركة

| النوع | العناصر |
|---|---|
| Ports للقنوات | `ChannelAdapter` و`ChannelSender` و`ChannelMediaFetcher` (`app/channels/adapter.py:184`)، و`ChannelPolicy` (`app/channels/policy.py:303`) |
| Ports للدفع | `PaymentProvider` (`app/integrations/billing/base.py:134`)، و`CheckoutProvider` و`RecurringProvider` وثلاثة أخرى (`app/integrations/billing/checkout.py:246`) |
| Ports للبريد والتخزين | `EmailProvider` (`app/integrations/email/base.py:133`)، و`MediaStorage` و`SignedUrlStorage` (`app/core/storage.py:74`) |
| Ports لـ Meta | `OwnershipVerifier` و`OnboardingClient` و`MessagingLimitReader` في ‎`app/integrations/whatsapp/`‎ |
| Base classes مشتركة | `TenantScopedRepository` (`app/repositories/base.py:60`)، و`ReliableQueue` (`app/workers/queue.py:475`)، و`CommittingRoute` (`app/api/route.py:45`) |
| حزم الـ frontend | `packages/ui` و`packages/api-client` و`packages/session` و`packages/i18n` و`packages/config` |
| **بلا تجريد** | الـ job queue والـ LLM: الكود يستخدم التنفيذ مباشرة. راجع [09](09-migration-feasibility.md#42-layered--hexagonal-انتقائي) |

جودة استخدام هذه التجريدات في [05-design-patterns.md](05-design-patterns.md).

---

## 18. ما هو مخطط ولم يُبنَ بعد

| البند | المصدر |
|---|---|
| Platform console (FE-9) | `FRONTEND_PLAN.md:642` وما بعدها |
| موقع marketing الكامل (FE-10) وتقوية الإطلاق (FE-11) | `FRONTEND_PLAN.md` |
| قائمة مستخدمي المنصة (FEB-10) | `FRONTEND_PLAN.md:764` |
| أدوات agents للطلبات والتذاكر والمواعيد والمنتجات | `claude.md` §19، وغير موجودة في الكود |
| قنوات Instagram وMessenger وغيرهما | الأساس موجود في ‎`app/channels/`‎، والمنفذ WhatsApp فقط |
| zero-downtime releases وerror monitoring | `README.md:53` |

</div>
