<div dir="rtl">

# 05 — جرد الـ Design Patterns

يسجل هذا المستند الـ patterns **الموجودة فعلًا** بمواقعها وأدلتها وجودة تطبيقها. وجود مكتبة أو اسم class لا يُحسب pattern.
المعماريات (وليس الـ patterns) في [03-architecture-analysis.md](03-architecture-analysis.md).

**طريقة القراءة**

- **الجودة:** قوي، جيد، مقبول، ضعيف.
- **الثبات:** هل يُطبَّق بنفس الشكل في كل مكان يخصه؟
- **تعقيد زائد؟** هل يضيف تعقيدًا لا يحتاجه المشروع؟

---

## 1. Creational Patterns

| الـ pattern | الموقع | الغرض والدليل | الجودة | الثبات | تعقيد زائد؟ | هل الأبسط أفضل؟ |
|---|---|---|---|---|---|---|
| Factory functions (Simple Factory) | `app/workers/runner.py:161`، `app/integrations/billing/__init__.py:44`، `app/integrations/email/__init__.py:21`، `app/core/storage.py:324`، `app/main.py:109` | اختيار التنفيذ من الإعدادات | قوي | ثابت | لا | لا، هو الأبسط |
| Factory Method (بصيغة GoF) | غير موجود | لا توجد subclasses تحدد نوع المنتج | — | — | — | — |
| Abstract Factory | `app/channels/adapter.py:184` | الـ `ChannelAdapter` يعطي عائلة متوافقة لكل قناة: `sender` و`media_fetcher` و`address` و`parse` | جيد | جزئي: قناة واحدة منفذة | مقبول، لأنه أساس القنوات القادمة | لا |
| Singleton | `app/core/config.py:1862`، `app/channels/registry.py:116` | `lru_cache` لكائن واحد لكل عملية، وموارد `app.state` | جيد | ثابت | لا | لا |
| Builder | غير موجود | بناء الاستعلامات من SQLAlchemy وليس pattern في المشروع | — | — | — | — |
| Prototype | غير موجود | نسخ الحملة (`app/services/campaign_service.py:1454`) عملية أعمال وليست pattern | — | — | — | — |

---

## 2. Structural Patterns

| الـ pattern | الموقع | الغرض والدليل | الجودة | الثبات | تعقيد زائد؟ | هل الأبسط أفضل؟ |
|---|---|---|---|---|---|---|
| Adapter | `app/integrations/whatsapp/adapter.py:415`، `app/integrations/billing/paymob.py:466`، `app/integrations/email/resend.py:47`، `app/core/object_store.py:100`، `app/core/storage.py:208` | تحويل كل مزود إلى واجهة داخلية | قوي | جيد، ما عدا OpenAI الذي يُستخدم client الخاص به مباشرة | لا | لا |
| Facade | `app/services/messaging_service.py:376` | واجهة إرسال واحدة فوق نحو 11 متعاونًا: المحادثات والقوالب والحدود والـ ledger والتشفير | قوي في الهدف، والدالة الداخلية طويلة | ثابت: كل إرسال يمر منه | لا | تقسيم ‎`_dispatch`‎ فقط |
| Proxy (Protection) | `app/core/net.py:211` | `GuardedTransport` يمنع الاتصال بعناوين داخلية (SSRF) قبل تنفيذ الطلب | قوي | ثابت في كل clients الخارجية | لا | لا |
| Decorator | `app/api/route.py:45` | `CommittingRoute` يحيط الـ handler بالـ commit والعمل المؤجل. منفذ بالوراثة من `APIRoute` | قوي | ثابت | لا | لا |
| Bridge | غير موجود | — | — | — | — | — |
| Composite | غير موجود | — | — | — | — | — |
| Flyweight | غير موجود | — | — | — | — | — |

---

## 3. Behavioral Patterns

| الـ pattern | الموقع | الغرض والدليل | الجودة | الثبات | تعقيد زائد؟ | هل الأبسط أفضل؟ |
|---|---|---|---|---|---|---|
| Strategy | `app/channels/policy.py:303`، `app/workers/retry.py:198`، `app/services/entitlement_terms.py:38`، `app/services/follow_up_writer.py:72` | سياسات قابلة للتبديل: قواعد القناة، إعادة المحاولة، شروط الخطة | قوي | ثابت | لا | لا |
| Observer | `app/core/events.py:300`، `app/services/realtime.py:125` | أحداث ORM تجمع hints ثم تُنشر للمشتركين | مقبول | به ثغرتان: لا يراعي savepoints (ARCH-26)، والـ bulk updates لا تطلق hint، والثانية موثقة | لا | نشر صريح من الـ services أوضح، لكنه أسهل في النسيان |
| Command | `app/workers/queue.py:1051` | `AgentJob` يحمل طلب عمل مُسلسَلًا يُنفَّذ لاحقًا في عملية أخرى | قوي | ثابت في الـ queues الثلاث | لا | لا |
| Template Method | `app/repositories/base.py:79` و`app/repositories/base.py:86` | ‎`_tenant_filter`‎ إجباري، و‎`_select`‎ يستخدمه دائمًا | قوي، وهو أساس العزل | ثابت في الـ repositories، ويُتجاوَز بالـ SQL المباشر | لا | لا |
| State (جداول انتقال) | `app/db/models/lead.py:114`، `app/db/models/invoice.py:215`، `app/db/models/topup.py:213`، `app/db/models/custom_plan_offer.py:93` | جدول صريح للانتقالات المسموحة. ليس صيغة GoF بـ classes | قوي | جيد في الفوترة والـ leads، وأقل صراحة في الحملات والمتابعات | لا | لا، الجداول أبسط من State classes |
| Chain of Responsibility | `app/main.py:147` وما بعدها | سلسلة middleware بترتيب مقصود | قوي | ثابت | لا | لا |
| Iterator | لغة Python (async generators) | ليس قرارًا معماريًا | — | — | — | — |
| Interpreter | غير موجود | — | — | — | — | — |
| Mediator | غير موجود | لا يوجد command bus | — | — | — | لا حاجة له |
| Memento | غير موجود | snapshots الأسعار سجلات أعمال وليست Memento | — | — | — | — |
| Visitor | غير موجود | — | — | — | — | — |

---

## 4. Application Patterns

| الـ pattern | الموقع | الغرض والدليل | الجودة | الثبات | تعقيد زائد؟ | هل الأبسط أفضل؟ |
|---|---|---|---|---|---|---|
| Repository | ‎`app/repositories/`‎ (41 ملفًا)، والأساس `app/repositories/base.py:60` | الوصول للبيانات بعزل إجباري | قوي في التصميم | **غير ثابت:** 161 statement في الـ services (ARCH-11) | لا | الإبقاء عليه، والسماح باستعلامات قراءة معلنة في مكان واحد |
| Unit of Work | session لكل request مع `app/api/route.py:45`، وصيغة صريحة في `app/services/document_indexing.py:970` | حدود transaction واضحة | قوي | غير ثابت: commits داخل 10 services | لا | توحيد الأسلوب مثل `document_indexing` |
| Service Layer | ‎`app/services/`‎ | منطق الأعمال خارج الـ routes | جيد | ثابت | لا | تقسيم الكبير منها |
| Data Mapper | SQLAlchemy ORM في ‎`app/db/models/`‎ | فصل الجداول عن الكود | قوي | ثابت، وبلا relationships عمدًا | لا | لا |
| Active Record | غير موجود | — | — | — | — | — |
| DTO | ‎`app/schemas/`‎ (339 class) | عقود الدخول والخروج | جيد | 23 import من الـ services داخل الـ schemas (ARCH-12) | لا | نقل الثوابت المشتركة إلى مكان محايد |
| Dependency Injection | `app/api/dependencies.py`، وconstructor injection | تجميع في مكان واحد | جيد | الـ services تبني الـ repositories بنفسها | لا | مقبول |
| Specification | `app/repositories/campaign_repository.py:55` | `AudienceFilter` يصف الجمهور ككائن يُترجم لاستعلام | جيد | محصور في الحملات | لا | لا |
| Transaction Script | أغلب الـ services، وأوضحها `app/services/campaign_service.py:1953` | إجراء متسلسل كامل لكل عملية | مقبول | ثابت | لا | نعم: تقسيم الإجراءات الطويلة إلى خطوات مسماة |
| Domain Model | ‎`app/db/models/`‎ | قواعد قليلة على الـ entities مثل `can_transition_to` في `app/db/models/lead.py:279` | مقبول، ويميل إلى anemic | جزئي | لا | نعم، البقاء على الشكل الحالي أبسط |

---

## 5. Distributed Patterns

| الـ pattern | الموقع | الغرض والدليل | الجودة | الثبات | تعقيد زائد؟ | هل الأبسط أفضل؟ |
|---|---|---|---|---|---|---|
| Inbox (idempotent consumer) | `app/services/channel_ingestion_service.py:186`، `app/api/v1/payment_webhooks.py` | event log بمفتاح فريد لكل event | قوي | ثابت في WhatsApp وPaymob والبريد | لا | لا |
| Transactional Outbox | `app/db/models/email.py:90`، `app/repositories/email_repository.py:99` | صف البريد يُكتب مع نفس الـ transaction، وworker يرسله | قوي | للبريد فقط (ARCH-29) | لا | لا، وتعميمه على الـ agent jobs مفيد (ARCH-02) |
| Retry مع backoff وjitter | `app/workers/retry.py:198` | فئات أخطاء محددة قابلة للإعادة | قوي | ثابت | لا | لا |
| Lease / Claim | `app/workers/queue.py:563`، `app/repositories/agent_turn_repository.py`، `app/workers/campaign_worker.py:75` | عامل واحد لكل عمل مع انتهاء صلاحية | قوي في PostgreSQL، وبه سباق في Redis (ARCH-27) | ثابت | لا | نقل التجديد والتثبيت إلى Lua مثل بقية العمليات |
| Dead Letter Queue | `app/workers/queue.py:124` | حفظ ما فشل مع سببه، وأمر replay للمشغّل | قوي | ثابت | لا | لا |
| Engagement barrier | `app/workers/ai_worker.py:765`، `app/workers/queue.py:607` | نقطة لا يُعاد بعدها العمل لأنه قد يكون وصل للعميل | قوي، ومبتكر | للـ agent فقط، وهو المكان الصحيح | لا | لا |
| Intent then result (ADR-093) | `app/services/messaging_service.py:986` | منع الإرسال المزدوج | قوي | ثابت في كل المسارات | لا | لا |
| Bulkhead | `app/services/extraction.py:96`، `app/core/config.py:572` | حدود توازي محلية | مقبول | جزئي (ARCH-15) | لا | فصل العمليات بـ `WORKER_KINDS` أبسط من مكتبة |
| Circuit Breaker | غير موجود | — | — | — | — | مفيد لـ OpenAI وMeta (ARCH-15) |
| Saga | غير موجود | state machines مع reconciliation تكفي | — | — | — | نعم، الوضع الحالي أبسط |
| CQRS وEvent Sourcing | غير موجودين | — | — | — | — | لا حاجة لهما |
| API Gateway | غير موجود | nginx reverse proxy | — | — | — | لا حاجة له مع خدمة واحدة |
| Strangler Fig / Parallel Change | `alembic/versions/20260929_0082_channel_foundation.py` | إضافة نموذج القنوات بجانب القديم مع triggers تحافظ على التساوي، ثم الإلزام لاحقًا | قوي | مرة واحدة في القنوات | لا | لا |

---

## 6. ملاحظات عامة

**ما يعمل جيدًا**

1. الـ patterns موجودة لأسباب حقيقية، وأغلبها مربوط بـ ADR يشرح السبب. لا توجد patterns أُضيفت للزينة.
2. الجزء الموزع هو الأقوى: Inbox وLease وEngagement barrier وIntent/Result تعمل معًا كمنظومة واحدة.
3. الـ ports عند المزودين الخارجيين تجعل الاختبارات ممكنة دون شبكة.

**ما يحتاج تحسينًا**

1. الـ Repository والـ Unit of Work صحيحان في التصميم وغير ثابتين في التطبيق. الأفضل كتابة القاعدة الفعلية بدل الاستمرار بقاعدة لا تُتبع.
2. الـ Transaction Scripts الطويلة هي مصدر أغلب التعقيد. تقسيمها لا يحتاج pattern جديدًا، بل أسماء وخطوات أصغر.
3. لا يوجد port للـ LLM ولا للـ queue، وهما أكثر مكانين يستفيدان من واحد.

**ما لا يُنصح بإضافته:** Mediator أو command bus، CQRS، Event Sourcing، Saga framework، State classes. كلها ستزيد التعقيد دون مقابل في حجم المشروع الحالي.

</div>
