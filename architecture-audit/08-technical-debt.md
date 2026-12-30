<div dir="rtl">

# 08 — صحة المعمارية والديون التقنية

يجمع هذا المستند الحكم على صحة المعمارية، والـ anti-patterns التي بُحث عنها، ثم **السجل الكامل للمشكلات الـ 32** بأدلتها، ثم التجارب التي أُجريت.
كل المستندات الأخرى تشير إلى المشكلات بمعرفاتها (`ARCH-01` حتى `ARCH-32`)، وهذا هو المصدر الوحيد لتفاصيلها. وسوم التحقق معرّفة في [01-executive-summary.md](01-executive-summary.md#9-وسوم-الأدلة-المستخدمة-في-كل-المستندات).

---

## 1. صحة المعمارية: 15 بُعدًا

| البعد | التقييم | السبب |
|---|---|---|
| Coupling | متوسط | صفر module cycles عند التحميل، لكن 690 import بين domains مختلفة، و45 زوجًا في الاتجاهين |
| Cohesion | جيد داخل أغلب الملفات، ضعيف في القليل الكبير | 424 وحدة متخصصة، مع استثناءات مثل `CampaignService` |
| Modularity | متوسط | الـ domains واضحة بالأسماء وغير مفروضة |
| Separation of concerns | متوسط | الـ routes رقيقة، والـ SQL والـ transactions خارج مكانها الموثق |
| Dependency direction | جيد في الاتجاه العام | الاستثناءات محصورة ومعدودة (ARCH-12) |
| Maintainability | جيد مع نقاط ساخنة | mypy strict، وصفر `TODO`/`FIXME`، و201 ADR، مقابل 66 دالة تتجاوز 100 سطر |
| Extensibility | جيد عند الحواف، متوسط في الداخل | إضافة قناة أو مزود دفع سهلة، وإضافة مزود AI أو broker ليست كذلك |
| Testability | قوي | 5,831 test function في الـ backend بتغطية 92% ([02](02-project-inventory.md#14-الاختبارات))، وكل مزود خارجي قابل للاستبدال |
| Observability | جيد في الـ backend، ضعيف في الـ frontend | 91 alert rule مختبَرة، وtracing مغلق |
| Scalability | غير مقيسة | حدود معروفة بالقراءة والتجربة (ARCH-01 وARCH-13)، ولا load test |
| Reliability | متوسط | الإرسال ممتاز، وحالتا فقدان صامت للرد (ARCH-02 وARCH-03) |
| Security | جيد في التطبيق، يحتاج عملًا في التشغيل | [06-security-assessment.md](06-security-assessment.md) |
| Deployment complexity | منخفضة في التصميم، غير مثبتة عمليًا | Compose على host واحد، ولا نشر ناجح |
| Operational complexity | متوسطة إلى عالية | خطوات يدوية كثيرة في runbook من 2,712 سطرًا |
| Technical debt | متوسط ومركّز | موجود في ملفات محددة، وليس منتشرًا |

---

## 2. الـ anti-patterns

| ما بُحث عنه | النتيجة | الدليل |
|---|---|---|
| Distributed monolith | **غير موجود** | لا خدمات منفصلة تتنادى متزامنًا ([03](03-architecture-analysis.md#12-لماذا-ليس-distributed-monolith)) |
| God object / god module | **موجود** | `CampaignService` بـ 3,293 سطرًا و63 method (ARCH-10) |
| Circular dependencies | **شبه معدومة بين الوحدات، وموجودة بين الـ domains** | صفر دورات عند التحميل، و3 دورات ثنائية بـ lazy imports، و14 من 15 domain في دورة واحدة |
| Duplicated logic | **لا نسخ حرفي** | تحليل آلي لأجسام الدوال: لا يوجد زوج متطابق بحجم 90 عقدة AST أو أكثر. التشابه غير الحرفي لم يُقَس |
| Leaky abstractions | **موجودة في مواضع محددة** | الـ schemas تستورد من الـ services، والـ WhatsApp adapter يقرأ من القاعدة بنفسه (ARCH-12) |
| Over-engineering | **غير غالب** | أغلب التعقيد مرتبط بخطر حقيقي موثق. الاستثناء النسبي هو حجم الفوترة: 20,577 سطرًا قبل أول عميل |
| Under-engineering | **موجود في التشغيل** | لا staging، ولا نشر ناجح، ولا طبقة عزل ثانية |
| Tight coupling | **موجود بين الـ domains** | 68 foreign key و690 import عابرة |
| Missing boundaries | **موجود** | لا public interface لأي domain، ولا فحص آلي في الـ backend |
| Unnecessary dependencies | **غير موجودة** | 23 dependency مباشرة، وكلها مستخدمة. ملاحظة صغيرة: `anyio` مستخدمة مباشرة (`app/services/realtime.py:41`) وغير معلنة |
| Inconsistent conventions | **موجودة** | أسلوبان للكتابة المزدوجة (ARCH-29)، وأسلوبان لملكية الـ transaction (ARCH-11) |

---

## 3. توزيع المشكلات

| الدرجة | العدد | معناها هنا |
|---|---|---|
| Critical | 0 | تسريب بيانات أو فقد مالي أو توقف مؤكد يحدث الآن |
| High | 8 | تُغلق قبل أول إطلاق |
| Medium | 17 | تُغلق خلال أول مراحل التشغيل، أو قبل التوسع |
| Low | 6 | تحسين مفيد دون استعجال |
| Informational | 1 | للعلم فقط |
| **الإجمالي** | **32** | |

الحجم المذكور مع كل مشكلة (XS حتى XL) معرّف في [09-migration-feasibility.md](09-migration-feasibility.md#1-كيف-تُقرأ-التقديرات)، وهو يصف نطاق التغيير وليس الوقت.

---

## 4. سجل المشكلات

### 4.1 High

#### ARCH-01 — قراء الـ SSE يستنزفون Redis pool المشترك

- **الدليل:** pool واحد لكل عملية بحد 20 (`app/core/redis.py:40`، `app/core/config.py:476`). كل workspace له inbox مفتوح يحجز اتصالًا دائمًا تقريبًا (`app/services/realtime.py:188`)، والـ hub يستخدم نفس الـ client (`app/api/v1/events.py:45`).
- **الأثر:** عند نحو 20 workspace مفتوحًا على نسخة واحدة تفشل باقي عمليات Redis فيها: التجديد والخروج وtickets وتسليم الرسائل للـ queue.
- **الاتجاه:** pool منفصل للقراء، أو قارئ واحد لكل عملية يقرأ كل الـ streams.
- **الحجم:** S. **التحقق:** تشغيل (تجربة محلية بـ Redis بديل) + كود.
- **التفاصيل:** [07-reliability-assessment.md](07-reliability-assessment.md#41-arch-01--sse-يستنزف-redis-pool-المشترك).

#### ARCH-02 — agent job مفقود لا يُستعاد ولا يظهر

- **الدليل:** بعد قبول الـ job يصبح الـ event `PROCESSED`، والاسترداد يعمل على `RECEIVED` فقط. `promote_due` يحذف ثم يضيف في أمرين منفصلين (`app/workers/queue.py:666`، `app/workers/queue.py:667`). لا توجد alert rule تكشف رسالة معالجة بلا turn.
- **الأثر:** رسالة عميل تبقى بلا رد، ولا يعلم أحد.
- **الاتجاه:** دورة استرداد للرسائل الحديثة بلا turn، وhandoff للقديمة، وmetric وتنبيه، و`promote_due` في Lua.
- **الحجم:** S. **التحقق:** تشغيل (نافذة `promote_due`) + كود.
- **التفاصيل:** [07-reliability-assessment.md](07-reliability-assessment.md#42-arch-02--agent-job-مفقود-لا-يُستعاد-ولا-يظهر).

#### ARCH-03 — تعطل مزود الـ AI يترك العميل بلا رد وبلا handoff

- **الدليل:** لا إعادة بعد `engage` (`app/workers/ai_worker.py:372`، `app/workers/ai_worker.py:765`)، و`charge_state` الخاص بالـ turn يصبح `RELEASED` بسبب `GENERATION_FAILED` كما يثبت اختبار المشروع (`tests/integration/test_ai_turn_charging.py:379`). التنبيهات تصل إلى فريق المنصة فقط (`deploy/monitoring/alerts.yml:818`، `deploy/monitoring/alerts.yml:837`)، والـ runbook يطلب من المشغّل استخراج المحادثات بـ SQL والرد يدويًا (`docs/RUNBOOK.md:567`).
- **الأثر:** كل رسالة تصل أثناء تعطل OpenAI تبقى بلا رد، والمحادثة تظل في وضع AI.
- **الاتجاه:** عندما يكون `charge_state` هو `RELEASED` فقط، حيث يعرف النظام أن شيئًا لم يُرسل: رسالة قصيرة ثم handoff، مثل مسار الرد الفارغ (`app/workers/ai_worker.py:1001`).
- **الحجم:** S. **التحقق:** كود + اختبار موجود في المشروع (قُرئ ولم يُشغَّل).
- **التفاصيل:** [07-reliability-assessment.md](07-reliability-assessment.md#43-arch-03--تعطل-مزود-الـ-ai-يترك-العميل-بلا-رد).

#### ARCH-04 — النظام لم يُنشر قط، ومسار النشر لا يكتمل على host جديد

- **الدليل:**
  - `deploy.yml` عمل مرتين (2026-08-23 و2026-08-25) وفشل فيهما، ولا توجد staging.
  - الـ workflow ينقل ملف Compose ومجلد ‎`nginx/`‎ فقط (‎`.github/workflows/deploy.yml:226`‎)، بينما Compose يحتاج ثلاثة ملفات من ‎`deploy/monitoring/`‎ (`docker-compose.prod.yml:758`، ‎`:759`‎، ‎`:785`‎).
  - النشر يستخدم ‎`/opt/wasla`‎ (‎`.github/workflows/deploy.yml:235`‎)، والنسخ الاحتياطي يستخدم ‎`/srv/wasla`‎ (`deploy/systemd/wasla-backup.service:26`).
  - لا أسرار ولا متغيرات نشر معرّفة في GitHub وقت التدقيق، لا على مستوى الـ repository ولا بيئة `production`. ولا وثيقة تسمي مزود الاستضافة.
- **الأثر:** أول إطلاق سيكون أول تجربة حقيقية لكل شيء معًا.
- **الاتجاه:** نقل ملفات المراقبة، وتوحيد المسار، ثم staging كاملة، ثم تجربة نشر ورجوع.
- **الحجم:** S للملفات، وM مع staging. **التحقق:** تشغيل (سجل GitHub، وتجربة الملف الغائب) + كود.

#### ARCH-05 — إعداد TLS على الـ host يُمحى في النشر التالي

- **الدليل:** خطوات TLS في `docs/DEPLOYMENT.md` تطلب تعديل `nginx/nginx.conf` والمنفذ المنشور على الـ host، والـ workflow ينقل نسخة الـ repository فوقهما في كل مرة (‎`.github/workflows/deploy.yml:229`‎). كتلة 443 في الـ repository معلّقة (`nginx/nginx.conf:76`).
- **الأثر:** النشر الثاني يعيد الـ API إلى إعداد بلا HTTPS، فتتوقف الواجهة والـ webhooks.
- **الاتجاه:** إعداد TLS داخل الـ repository بمتغيرات، أو ملف إضافي على الـ host لا يلمسه النشر، أو TLS عند مزود خارجي.
- **الحجم:** S. **التحقق:** كود.

#### ARCH-06 — نقاط فشل مفردة، وRPO فعلي نحو 24 ساعة

- **الدليل:** host واحد، وPostgreSQL واحدة، وRedis واحد (`docker-compose.prod.yml`). الهدف 5 دقائق (`docs/BACKUP.md:509`)، والفعلي نحو 24 ساعة (`docs/BACKUP.md:601`) لأن WAL archiving غير مفعّل. Redis والوسائط خارج النسخ الاحتياطي.
- **الأثر:** عطل في الـ host يوقف كل الشركات، وقد يفقد يوم عمل كامل من المحادثات والفواتير.
- **الاتجاه:** PostgreSQL مُدارة بـ PITR، ووسائط على object storage.
- **الحجم:** M. **التحقق:** كود + وثائق المشروع.

#### ARCH-07 — ثغرة HIGH في `pypdf` توقف النشر، وفحص أمني فاشل دائمًا

- **الدليل:**
  - `pypdf` 6.21.4 (`requirements.lock:1178`) مصابة بـ `CVE-2026-150312` بدرجة HIGH، والإصلاح في 7.2.0، والقيد ‎`<7`‎ في `pyproject.toml:46` يمنع الترقية. ملف PDF مصمم خصيصًا قد يستهلك ذاكرة كبيرة.
  - خطوة Trivy في `deploy.yml` تستخدم نفس الأداة ونفس الحدود التي فشلت في `security.yml`، وjob النشر يعتمد عليها. إذن **أي إصدار بهذه النسخة سيُرفض قبل الوصول إلى الـ host** (استنتاج من الكود والسجل، ولم يُجرَّب نشر).
  - `security.yml` فشل في 18 من 19 تشغيلًا مجدولًا على `main` ضمن آخر 40 تشغيلًا، وآخر تشغيل على الـ branch الفعلي (2026-11-06) فشل أيضًا.
  - أسباب الفشل الثلاثة محددة: `pypdf`، و`black` 26.5.1 (`CVE-2026-114134`، أداة تطوير فقط)، و40 نتيجة gitleaks كلها قيم اختبار أو أمثلة وثائق أو digests مولّدة. المشروع يعرف السببين الأخيرين ومسجلان في ADR-188 (`DECISIONS.md:7898`)، أما ثغرة `pypdf` هذه فأحدث منه.
- **الأثر:** باب محتمل لاستهلاك الذاكرة من ملفات العملاء (يحد منه child process بحدود في `app/services/pdf_extract_child.py:47`)، ونشر متوقف، وفحص أحمر دائم يخفي أي مشكلة جديدة.
- **الاتجاه:** ترقية `pypdf` و`black`، وbaseline لـ gitleaks، وتشغيل الفحص المجدول على الـ branch الذي يُطوَّر فعلًا. ترقية `pypdf` قد تغيّر النص المستخرج من بعض ملفات PDF العربية كما حدث في الترقية السابقة (`DECISIONS.md:7895`)، فيلزم تشغيل اختبارات الاستخراج معها.
- **الحجم:** S. **التحقق:** تشغيل (سجلات GitHub، وفحص شكل النتائج الـ 40 دون عرض قيمها) + كود.

#### ARCH-08 — حسابات طاقم المنصة بلا MFA ولا إعادة تأكيد ولا rate limit

- **الدليل:** لا MFA (`docs/API.md:1238`)، والـ reauth proof لحذف الحساب فقط (`app/core/reauth.py:41`)، وكل الـ 74 route تحت ‎`/platform/*`‎ بلا rate limit، ولا `limit_req` في `nginx/nginx.conf`.
- **الأثر:** كلمة مرور واحدة مسروقة تفتح بيانات كل الشركات وفوترتها.
- **الاتجاه:** rate limit فورًا، ثم إعادة تأكيد الهوية للعمليات الخطرة، ثم MFA قبل فتح الـ console.
- **الحجم:** XS للـ rate limit، وS لإعادة تأكيد الهوية، وM للـ MFA. **التحقق:** تشغيل (حصر الـ routes) + كود.
- **التفاصيل:** [06-security-assessment.md](06-security-assessment.md#52-طاقم-المنصة-arch-08).

### 4.2 Medium

#### ARCH-09 — عزل الـ tenants في طبقة التطبيق فقط

- **الدليل:** لا RLS (ADR-115، وتصميم مؤجل في ADR-185). 15 مرجعًا بين جدولين مرتبطين بـ tenant بلا تحقق من القاعدة. ADR-115 يقول إن المفاتيح المركبة على كل العلاقات (`DECISIONS.md:5966`)، وهذا غير دقيق.
- **الأثر:** لا تسريب معروف، لكن خطأ واحد في استعلام جديد لا توجد طبقة تحته توقفه.
- **الاتجاه:** RLS على جداول المعرفة أولًا، وcomposite key لـ `campaigns.template_id`.
- **الحجم:** M. **التحقق:** تشغيل (تحليل metadata) + كود.
- **التفاصيل:** [06-security-assessment.md](06-security-assessment.md#3-عزل-الـ-tenants).

#### ARCH-10 — god module ودوال طويلة جدًا

- **الدليل:** `CampaignService` بـ 3,293 سطرًا (`app/services/campaign_service.py:331`)، و‎`answer()`‎ بـ 453 (`app/agents/orchestrator.py:514`)، و‎`dispatch_batch()`‎ بـ 412 (`app/services/campaign_service.py:1953`)، و‎`_dispatch()`‎ بـ 395 سطرًا و15 معاملًا (`app/services/messaging_service.py:986`)، و‎`render()`‎ بـ 340 (`app/services/email_templates.py:216`). 241 دالة تتجاوز 60 سطرًا. الأعداد تشمل التعليقات.
- **الأثر:** صعوبة المراجعة، واحتمال أعلى للخطأ في أخطر المسارات، ويخالف `claude.md` §52 و§61.
- **الاتجاه:** تقسيم `CampaignService` إلى التأليف والجمهور والإرسال والتقارير، واستخراج خطوات مسماة من الدوال الطويلة دون تغيير السلوك.
- **الحجم:** M. **التحقق:** تشغيل (تحليل AST).

#### ARCH-11 — قواعد الطبقات المكتوبة لا يتبعها الكود

- **الدليل:** 161 SQL statement في 39 ملف service و57 في `platform`، خلاف `app/repositories/base.py:3` و`ARCHITECTURE.md:81`. commits في 10 ملفات service، خلاف `ARCHITECTURE.md:88`. قائمة المواضع في [03](03-architecture-analysis.md#23-قواعد-موثقة-لا-يتبعها-الكود-arch-11).
- **الأثر:** مراجع جديد يعتمد على قاعدة غير صحيحة، والـ filter الإجباري للـ tenant يُتجاوَز خارج الـ repositories.
- **الاتجاه:** كتابة القاعدة الفعلية: متى يجوز SQL ومتى يجوز commit في service، ثم فرضها آليًا على الكود الجديد.
- **الحجم:** M. **التحقق:** تشغيل (تحليل AST).

#### ARCH-12 — اعتماديات معكوسة وحدود domains غير مفروضة

- **الدليل:** `services → workers` 15، و`schemas → services` 23، و`services → agents` 5، وغيرها في [03](03-architecture-analysis.md#24-اتجاه-اعتماديات-معكوس-arch-12). لا import-linter ولا اختبار معماري في الـ backend.
- **الأثر:** أي فصل مستقبلي يصبح مكلفًا، والحدود تتآكل مع كل ميزة.
- **الاتجاه:** import contracts في الـ CI بـ baseline، ثم نقل تعريف الـ queues إلى port محايد، ونقل الثوابت المشتركة خارج الـ services.
- **الحجم:** M. **التحقق:** تشغيل (تحليل AST).

#### ARCH-13 — سقف إنتاجية الـ worker

- **الدليل:** turn واحد في كل مرة لكل عملية (`app/workers/ai_worker.py:284`)، و13 نوع عمل في event loop واحد وpool واحد من 15 اتصالًا (`app/workers/runner.py:254`)، وحملات متتابعة (`app/workers/campaign_worker.py:173`)، وFIFO عامة بلا عدالة بين الشركات وبلا حد للطول. المشروع يعرف نقطة العدالة ويقبلها (`ARCHITECTURE.md:631`).
- **الأثر:** شركة نشطة واحدة تؤخر ردود الباقي. قياس المشروع: الشركة الهادئة خُدمت في الترتيب 1,001.
- **الاتجاه:** فصل الـ agent worker في عملية مستقلة بـ `WORKER_KINDS`، وتوازي محدود داخل العملية، وحد لكل شركة.
- **الحجم:** M. **التحقق:** كود + قياس المشروع. الأثر الفعلي تحت الحمل: خطر محتمل.

#### ARCH-14 — انقطاع مع كل إصدار، ورجوع غير ممكن أحيانًا

- **الدليل:** `up -d --wait` يعيد إنشاء النسختين معًا (‎`.github/workflows/deploy.yml:248`‎). في تجربة بحاويات بديلة فشل 23 من 70 طلبًا خلال نحو 6 ثوانٍ. بعض الإصدارات تتطلب إيقاف الـ API والـ workers قبل الـ migration (`docs/RUNBOOK.md:1897`)، ولا توجد خطوة لذلك في الـ workflow.
- **الأثر:** أخطاء 502 مع كل نشر. الـ webhooks تعود لأن Meta تعيد الإرسال، وطلبات المستخدمين تفشل.
- **الاتجاه:** rolling update لنسختي الـ API، وقاعدة expand/contract لكل migration.
- **الحجم:** M. **التحقق:** تشغيل (حاويات بديلة، وليس التطبيق نفسه) + كود.

#### ARCH-15 — لا circuit breaker، وbulkhead جزئي

- **الدليل:** لا يوجد كود يوقف النداء بعد فشل متكرر. كل turn قد ينتظر حتى 3 محاولات بمهلة 60 ثانية (`app/integrations/openai/client.py:86`، `app/integrations/openai/client.py:91`).
- **الأثر:** أثناء عطل بطيء ينشغل الـ worker الوحيد بالانتظار، فيزيد أثر ARCH-03 وARCH-13.
- **الاتجاه:** breaker بسيط بحالة مشتركة في Redis لكل مزود، يفتح مسار الـ handoff فورًا.
- **الحجم:** S. **التحقق:** كود.

#### ARCH-16 — حماية ضعيفة للـ repository والإصدار

- **الدليل:** الـ repository عام، و`main` بلا حماية، ولا rulesets، وبيئة `production` بلا مراجعين. نشر `main` ينتظر نجاح `ci.yml` فقط (‎`.github/workflows/deploy.yml:27`‎)، ولا ينتظر `frontend.yml` ولا `security.yml`. و**tag باسم ‎`v*`‎ أو تشغيل يدوي ينشر دون انتظار الـ CI أصلًا** (‎`.github/workflows/deploy.yml:32`‎، ‎`:34`‎، وشرط الـ job في ‎`:170`‎).
- **الأثر:** حساب GitHub واحد له صلاحية كتابة يكفي للوصول إلى الإنتاج، ويمكن إصدار commit لم ينجح في الاختبارات. هذا يخالف `claude.md` §43.
- **الاتجاه:** branch وtag protection، ومراجع إجباري لبيئة `production`، وفحص نجاح الـ CI قبل نشر الـ tag.
- **الحجم:** XS. **التحقق:** تشغيل (GitHub API) + كود.

#### ARCH-17 — فجوات الـ observability

- **الدليل:** tracing مغلق افتراضيًا (`app/core/config.py:423`). لا error reporting ولا web vitals في الواجهة، وobservability مغلقة في إعداد الـ Workers. Prometheus يقرأ هدفًا واحدًا هو `api:8000`، فتظهر gauges الخاصة بالعملية من نسخة واحدة في كل مرة (`deploy/monitoring/prometheus.yml`)، أما العدادات فمجمعة في Redis وسليمة.
- **الأثر:** خطأ في متصفح العميل لا يصل إلى أحد، وامتلاء pool في نسخة قد لا يظهر.
- **الاتجاه:** error reporting للواجهة، وservice discovery بـ DNS لكل النسخ، وtracing بعينة صغيرة.
- **الحجم:** S. **التحقق:** كود.

#### ARCH-18 — تدوير المفاتيح غير مكتمل

- **الدليل:** لا `kid` في الـ JWT، فتغيير `JWT_SECRET` ينهي كل الجلسات (`docs/RUNBOOK.md:880`). `needs_rotation` موجودة ولا يستدعيها شيء (`app/core/crypto.py:229`)، فإعادة تشفير الـ credentials يدوية (`docs/RUNBOOK.md:885`).
- **الأثر:** التدوير الدوري مزعج فيُؤجَّل.
- **الاتجاه:** `kid` مع قبول مفتاحين مؤقتًا، وأمر تشغيلي لإعادة التشفير.
- **الحجم:** S. **التحقق:** كود.

#### ARCH-19 — شبكة داخلية مسطحة وأسرار في environment variables

- **الدليل:** شبكة bridge واحدة لكل الخدمات (`docker-compose.prod.yml:836`)، بلا TLS داخلي، وأسرار كمتغيرات بيئة. الاستثناء الوحيد ملف Slack (`docker-compose.prod.yml:812`). TLS الخارجي مغلق افتراضيًا (ARCH-05).
- **الأثر:** اختراق حاوية واحدة يصل شبكيًا إلى PostgreSQL وRedis.
- **الاتجاه:** شبكتان على الأقل (edge وdata)، وsecret files أو secret manager.
- **الحجم:** M. **التحقق:** كود.

#### ARCH-20 — نمو بيانات بلا حدود وتحليلات لحظية

- **الدليل:** لم يُعثر على حذف دوري لـ `messages` و`usage_events` و`analytics_events` و`audit_logs` و`agent_turns` و`tool_executions` و`email_messages`. احتفاظ الوسائط الافتراضي دائم (`app/core/config.py:629`). التحليلات من الجداول الأصلية (ADR-028).
- **الأثر:** نمو في التخزين والنسخ الاحتياطي وزمن الاستعادة، والتزام خصوصية غير محدد.
- **الاتجاه:** سياسة احتفاظ مكتوبة لكل جدول، ثم rollup وpartitioning عند الحدود التي سجلها المشروع.
- **الحجم:** M. **التحقق:** كود. الأثر: خطر محتمل.

#### ARCH-21 — ميزانية طلبات مشتركة مع إعادة قراءة لكل hint

- **الدليل:** 300 طلب في الدقيقة لكل الـ workspace (`app/core/config.py:886`)، وكل رسالة تجعل كل inbox مفتوح يعيد القراءة بنحو 2 إلى 4 طلبات (`frontend/apps/web/lib/stream-handlers.ts:224`).
- **الأثر:** فريق من 10 أشخاص مع 10 رسائل في الدقيقة قد يستهلك 200 إلى 400 طلب، أي يصل إلى الحد وتظهر أخطاء 429 (حساب نظري).
- **الاتجاه:** ميزانية لكل مستخدم بجانب ميزانية الشركة، وتجميع الـ hints القريبة في الواجهة.
- **الحجم:** S. **التحقق:** كود. الأثر: خطر محتمل.

#### ARCH-22 — نواقص وظيفية في الـ AI مقارنة بمواصفات المشروع

- **الدليل:** 4 أدوات فقط (`app/agents/registry.py:1020`)، وagent واحد يرد (`app/agents/orchestrator.py:422`)، ولا conversation summary، ولا personality أو triggers أو routing أو knowledge sources لكل agent (`app/db/models/agent.py:87`). المقارنة في [03](03-architecture-analysis.md#64-الفرق-عن-مواصفات-المشروع).
- **الأثر:** المنتج الحالي "مساعد واحد جيد لكل شركة"، وليس فريق موظفين متخصصين كما تصفه الرؤية.
- **الاتجاه:** قرار منتج أولًا: أي نقص يمنع أول عميل؟ ثم التنفيذ فوق الـ orchestrator الحالي.
- **الحجم:** L. **التحقق:** كود.

#### ARCH-23 — تشغيل الـ AI بلا versioning ولا fallback ولا تقييم بنموذج حقيقي

- **الدليل:** لا يُسجل إصدار الـ prompt أو إعدادات الـ agent مع الـ turn، والمسجل هو اسم النموذج فقط في الـ usage (`app/services/usage_service.py:253`). prompts ثابتة في الكود (`app/services/media_reader.py:58`، `app/services/sentiment_reader.py:49`، `app/services/knowledge_rerank.py:51`). لا نموذج بديل. التقييم بـ embeddings وهمية (`tests/fake_embeddings.py`).
- **الأثر:** لا يمكن معرفة سبب تغير جودة الردود، ولا مقارنة نموذجين بثقة.
- **الاتجاه:** hash للـ prompt والإعدادات مع كل turn، وport للمزود، وتقييم دوري اختياري بنموذج حقيقي.
- **الحجم:** M. **التحقق:** كود.

#### ARCH-24 — واجهة المنصة وبعض الـ APIs غير موجودة

- **الدليل:** `frontend/apps/console` فيها صفحة رئيسية وصفحة اختبار فقط. في الـ API لا توجد تفاصيل شركة عامة ولا قائمة مستخدمين ولا ‎`/platform/usage`‎ ولا ‎`/platform/analytics`‎ ولا ‎`/platform/system-health`‎ ولا `GET /public/plans`. يوجد ‎`/platform/overview`‎ و‎`/platform/tenants`‎ و‎`/platform/audit-logs`‎ وواجهات الفوترة. ولا يُحسب MRR ولا ARR ولا تكلفة AI تقديرية، والكود يقول إن ذلك مقصود لأن أسعار النماذج غير مخزنة وتعريف MRR لم يُحسم (`app/platform/platform_analytics.py:11`، `app/platform/platform_billing.py:15`). هذه الأرقام مطلوبة في `claude.md` §8 و§9.
- **الأثر:** تشغيل المنصة يحتاج أوامر وSQL بدل شاشة، ولا يعرف صاحب المنصة هامش ربح كل شركة.
- **الاتجاه:** بناؤها حسب FE-9، بعد ARCH-08.
- **الحجم:** L. **التحقق:** تشغيل (OpenAPI) + كود.

#### ARCH-25 — البريد المغلق يُسقط رسائل مهمة بصمت

- **الدليل:** `email_enabled` افتراضيًا `False` (`app/core/config.py:1126`)، وعندها يرجع الإرسال بلا أثر ومع debug log فقط (`app/services/email_service.py:187`). `docs/EMAIL.md:337` يحذر من ذلك صراحة.
- **الأثر:** استعادة كلمة المرور ترد 202 ولا ترسل شيئًا، وكذلك تنبيهات الأمن والفوترة.
- **الاتجاه:** تحذير واضح عند الإقلاع في الإنتاج، أو رفض الإقلاع إلا بتأكيد صريح.
- **الحجم:** XS. **التحقق:** كود.

### 4.3 Low

| المعرف | المشكلة | الدليل | الأثر | الاتجاه | الحجم | التحقق |
|---|---|---|---|---|---|---|
| ARCH-26 | الـ realtime hints لا تراعي الـ savepoints | `app/core/events.py:250` و‎`:263`‎ بلا فحص `in_nested_transaction`، بينما `app/db/after_commit.py:67` و‎`:77`‎ تفحصه | hint يخرج قبل الـ commit النهائي، أو يضيع مع rollback لـ savepoint، حتى أول قراءة تالية | نفس الفحص الموجود في `after_commit` | XS | تشغيل |
| ARCH-27 | سباق read-modify-write بين تجديد الـ lease وتثبيت المرحلة | `app/workers/queue.py:607` و‎`:627`‎ | قد تضيع علامة `ENGAGED`. يخفف الأثر الـ claim في القاعدة ومفتاح الإرسال | تحويل العمليتين إلى Lua | S | تشغيل: 900 من 4,000 ترتيب عشوائي |
| ARCH-28 | HTTP client جديد لكل AI turn | `app/workers/ai_worker.py:892` | مصافحة TLS جديدة في كل رد، أثرها غير مقيس | client واحد لعمر العملية | XS | كود |
| ARCH-29 | أسلوبان للكتابة المزدوجة في القاعدة والـ queue | `app/services/channel_ingestion_service.py:721` قبل الـ commit، و`app/services/knowledge_service.py:1194` بعده | معالجة خاصة لحالة NOT_FOUND (ADR-089) | توحيد الأسلوب على ‎`defer()`‎ مع ARCH-02 | S | كود |
| ARCH-30 | وثائق لم تعد تطابق الكود | القائمة أسفل الجدول | قرارات خاطئة أثناء حادث أو مراجعة | تصحيحها في commit وثائق واحد | S | تشغيل + كود |
| ARCH-31 | ملاحظات صغيرة متفرقة | القائمة أسفل الجدول | محدود | عند لمس كل ملف | S | كود |

**تفاصيل ARCH-30:**

- `docs/DEPLOYMENT.md:512` يقول "Eight rules" والملف فيه 91.
- تعليق `app/workers/runner.py:354` يقول "nine loops"، والأنواع أكثر من ذلك.
- `ARCHITECTURE.md:643` يقول إن الـ queues الثلاث قابلة لإعادة البناء، و`docs/BACKUP.md:42` يقول إن الرد يتأخر ولا يضيع، و`docs/RUNBOOK.md:1112` يقول العكس.
- ADR-115 النقطة 5 عن المفاتيح المركبة (`DECISIONS.md:5966`).
- وصف الوحدة في `app/platform/platform_analytics.py:11` يقول إنه لا توجد اشتراكات قبل Phase 13، والاشتراكات منفذة الآن.
- قواعد الطبقات في `ARCHITECTURE.md:81` و‎`:88`‎ و`app/repositories/base.py:3`.

**تفاصيل ARCH-31:**

- OFFSET pagination في 7 مواضع: `app/platform/billing_operations.py:158`، `app/platform/capacity_reduction_queue.py:149`، `app/platform/plan_admin.py:341`، `app/platform/platform_analytics.py:177`، `app/platform/topup_admin.py:165` و‎`:367`‎، `app/repositories/topup_repository.py:250`. مقبول لأنها قوائم منصة صغيرة.
- كل insert في `messages` يكتب في 10 indexes (بما فيها الـ primary key والـ unique constraints)، وفي `conversations` 16.
- الـ log redaction يعتمد على أسماء الحقول فقط (`app/core/logging.py:33`)، فلا يحمي سرًا داخل نص رسالة.
- `X-Request-ID` يُقبل من العميل بلا تحقق (`app/core/middleware.py:32`)، وnginx يستبدله.

### 4.4 Informational

#### ARCH-32 — عنوان قديم للـ API داخل nginx بعد النشر: لم يتكرر

كان الشك أن nginx يحتفظ بعنوان حاوية قديمة بعد إعادة إنشائها. في ثلاث إصدارات تجريبية متتالية بنفس إعداد الشبكة نجح 48 طلبًا من 48. لا توجد مشكلة مؤكدة، وتكفي ملاحظتها في أول staging.

---

## 5. التجارب التي أجريت

كل التجارب خارج الـ repository، وبأدوات مؤقتة أُزيلت بعدها. ما لم يُذكر هنا لم يُختبر بالتشغيل.

| التجربة | الطريقة | النتيجة | الحدود |
|---|---|---|---|
| استنزاف Redis pool (ARCH-01) | كود المشروع الحقيقي للـ hub والـ pool مع خادم Redis بديل على نفس الجهاز، ومشترك واحد لكل workspace | سليم عند 18 و19، وفشل عند 20 و25 بـ `Too many connections` | ليس Redis حقيقيًا ولا حملًا |
| نافذة `promote_due` (ARCH-02) | قطع الاتصال بين الأمرين | الـ job غير موجود في أي قائمة | حالة مصطنعة لإثبات الإمكانية |
| سباق الـ lease (ARCH-27) | 4,000 ترتيب عشوائي للخطوات | ضاعت علامة `ENGAGED` في 900 | النسبة لا تعبر عن الإنتاج |
| الـ hints مع savepoints (ARCH-26) | session حقيقية بـ savepoint متداخل | خرج الـ hint قبل الـ commit الخارجي | — |
| ملف مراقبة غائب (ARCH-04) | تشغيل حاوية بنفس شكل الـ mount | Docker رفض بدء الحاوية. وعند غياب ملف الـ secret بدأت الحاوية | نسخة Docker على Windows |
| فجوة الإصدار (ARCH-14) | nginx وحاويتان بديلتان تحتاجان 3 ثوانٍ للبدء، ثم `up -d --wait` | من 70 طلبًا: 47 نجحت، و22 أعطت 502، وواحد انتهت مهلته | لا يقيس زمن إقلاع التطبيق |
| عنوان nginx القديم (ARCH-32) | ثلاث إصدارات متتالية | 48 من 48 نجحت | — |
| تكرار الكود | مقارنة أجسام الدوال بعد توحيد الثوابت | لا تطابق بحجم 90 عقدة أو أكثر | لا يكشف التشابه غير الحرفي |
| نتائج gitleaks (ARCH-07) | وصف شكل كل قيمة دون عرضها | 40 نتيجة: digests مولّدة، وقيم اختبار، وأمثلة من وثائق المزود | يغطي آخر تشغيلين فقط |

**تحليل آلي للكود الحقيقي:** الـ imports، والـ SQL، والـ transactions، وأحجام الدوال، وmetadata القاعدة، والـ routes والصلاحيات والـ rate limits من ‎`create_app()`‎.

**لم يُشغَّل في هذا التدقيق:** مجموعات الاختبارات، والـ linters، والـ type checks، والـ builds، والـ migrations، والنظام تحت حمل، وأي اختبار اختراق.

</div>
