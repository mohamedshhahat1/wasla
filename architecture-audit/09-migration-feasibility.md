<div dir="rtl">

# 09 — جدوى التحولات المعمارية

يجيب هذا المستند عن سؤال: **لو أردنا تغيير المعمارية، ما الصعوبة والتكلفة والمخاطر، وهل يستحق الأمر؟**
كل تحول واقعي محلل بنفس العناصر: الوضع الحالي، الهدف وسببه، التعقيد، النطاق، المخاطر، الخطة، والحجم. المشكلات بمعرفاتها في [08-technical-debt.md](08-technical-debt.md#4-سجل-المشكلات).

**الخلاصة:** ستة تحولات محدودة تستحق التنفيذ. ثمانية لا تستحق الآن، منها اثنان إلى Microservices. ثلاثة لا تنطبق لأن المشروع ليس Microservices أصلًا.

---

## 1. كيف تُقرأ التقديرات

**الحجم يصف نطاق التغيير، وليس الوقت:**

| الحجم | المعنى |
|---|---|
| XS | ملف واحد أو أسطر قليلة |
| S | حتى نحو 10 ملفات في منطقة واحدة |
| M | من 10 إلى 50 ملفًا، أو جداول قليلة، أو تغيير بنية محدود |
| L | من 50 إلى 150 ملفًا، أو عدة domains |
| XL | أكثر من 150 ملفًا، أو نقل بيانات كل الشركات |
| XXL | أغلب الكود مع البنية والبيانات معًا |

**لا توجد person-days في هذا المستند.** لا توجد أدلة على حجم الفريق أو سرعته أو نسبة العمل بأدوات AI، وأي رقم سيكون تخمينًا.

**الثقة:** High عندما يعتمد التقدير على قياس من الكود، وMedium عندما يعتمد على جزء غير مُختبر، وLow عندما يعتمد على قرار خارجي غير معروف.

**افتراض مشترك:** لا توجد بيانات إنتاج حتى الآن. هذا يجعل أي تغيير في البيانات أو البنية **أرخص اليوم منه بعد أول عميل**.

---

## 2. مصفوفة الجدوى

| Current Architecture | Target Architecture | Complexity | Main Obstacles | Estimated Effort | Confidence | القرار |
|---|---|---|---|---|---|---|
| Layered Monolith | Modular Monolith بحدود مفروضة | Medium إلى High | 690 import عابرة، و45 زوجًا في الاتجاهين | L | High | **موصى به، تدريجيًا** |
| Layered | Hexagonal انتقائي (queue وLLM) | Medium | 46 ملف اختبار يستورد الـ queue مباشرة | M | High | **موصى به** |
| Shared Schema بلا RLS | Shared Schema مع RLS | Medium | sweeps وmetrics وpurge تقرأ عبر الشركات بنفس الدور | M | Medium | **موصى به بعد الإطلاق** |
| كتابة مزدوجة متزامنة | Event-Driven محدود: agent jobs قابلة للاستعادة | Low إلى Medium | تحديد الرسالة التي تستحق ردًا متأخرًا | S | High | **موصى به قبل الإطلاق** |
| Traditional (host واحد) | Cloud-Native بالحد الأدنى: خدمات مُدارة وstaging | Medium | مزود الاستضافة غير محدد، وشرط pgvector 0.8 | M | Medium | **موصى به** |
| Existing AI | Modular AI/RAG | Medium | التقييم بنموذج حقيقي مكلف وغير حتمي | M | Medium | **موصى به** |
| Monolith | Microservices | Very High | نفس عوائق الصف التالي، مضافًا إليها رسم الحدود من الصفر | XXL | High | غير موصى به |
| Modular Monolith | Microservices | Very High | 68 foreign key عابرة، وtransactions مشتركة | XXL | High | غير موصى به الآن |
| Shared Database | Database per Service | Very High | advisory locks وsavepoints وcomposite keys تعتمد على قاعدة واحدة | XXL | High | غير موصى به |
| Shared Schema | Schema per Tenant | Very High | 55 جدولًا لكل شركة، و143 migration لكل schema | XL | High | غير موصى به |
| Shared Schema | Database per Tenant | Very High | استعلامات الـ portfolio والفوترة والمنصة تعبر الشركات | XXL | High | غير موصى به |
| Layered | Clean Architecture شاملة | High | 85 service تستورد SQLAlchemy، والـ ORM هو الـ domain model | XL | High | غير موصى به |
| Layered | Vertical Slice شاملة | High | نقل 424 وحدة ومسارات 541 ملف اختبار | XL | High | تدريجيًا داخل الصف الأول فقط |
| ثلاثة تطبيقات frontend منفصلة | Micro Frontends | High | مشاركة الجلسة واتصال SSE بين الأجزاء | L | Medium | غير موصى به |
| Microservices | Modular Monolith | — | لا توجد microservices | — | High | لا ينطبق |
| Microservices | Traditional Monolith | — | لا توجد microservices | — | High | لا ينطبق |
| Distributed Monolith | Modular Monolith | — | النظام ليس distributed monolith | — | High | لا ينطبق |

---

## 3. التعقيد حسب 15 عاملًا

### 3.1 التحولات الموصى بها

| العامل | Modular Monolith | Hexagonal انتقائي | RLS | Durable jobs | Cloud-ready | Modular AI |
|---|---|---|---|---|---|---|
| Code coupling | High | Low | Medium | Low | Very Low | Medium |
| Database coupling | Low | Very Low | High | Low | Medium | Low |
| Service dependencies | Medium | Low | Low | Low | Low | Low |
| Internal communication | Low | Medium | Very Low | Medium | Low | Low |
| External integrations | Very Low | Medium | Very Low | Low | Low | High |
| Data migration | Very Low | Very Low | Low | Very Low | Low الآن، High لاحقًا | Very Low |
| API compatibility | Very Low | Very Low | Very Low | Very Low | Very Low | Low |
| Authentication | Very Low | Very Low | Low | Very Low | Low | Very Low |
| Background jobs | Low | Medium | High | Medium | Low | Low |
| Event processing | Low | Low | Low | Medium | Low | Very Low |
| Infrastructure | Very Low | Very Low | Medium | Very Low | High | Very Low |
| Testing | Medium | Medium | High | Medium | Medium | High |
| Deployment | Very Low | Low | Medium | Low | High | Low |
| Downtime risk | Very Low | Very Low | Low | Very Low | Low الآن | Very Low |
| Backward compatibility | Low | Low | Low | Low | Low | Low |
| **الإجمالي** | **Medium إلى High** | **Medium** | **Medium** | **Low إلى Medium** | **Medium** | **Medium** |

### 3.2 التحولات غير الموصى بها

| العامل | Microservices | DB per Service | Schema per Tenant | DB per Tenant | Clean شاملة | Vertical Slice شاملة | Micro Frontends |
|---|---|---|---|---|---|---|---|
| Code coupling | Very High | Very High | High | High | Very High | Very High | Medium |
| Database coupling | Very High | Very High | Very High | Very High | High | Low | Very Low |
| Service dependencies | Very High | Very High | Medium | Medium | Medium | Medium | Low |
| Internal communication | Very High | Very High | Low | Low | Very Low | Very Low | Medium |
| External integrations | Medium | Low | Low | Low | Low | Very Low | Low |
| Data migration | High | Very High | Very High | Very High | Very Low | Very Low | Very Low |
| API compatibility | Medium | Medium | Low | Low | Very Low | Very Low | Low |
| Authentication | High | Medium | Medium | High | Low | Very Low | High |
| Background jobs | High | High | Very High | Very High | Low | Low | Very Low |
| Event processing | Very High | Very High | Low | Medium | Low | Very Low | Medium |
| Infrastructure | Very High | High | Medium | Very High | Very Low | Very Low | Medium |
| Testing | Very High | Very High | High | Very High | High | High | High |
| Deployment | Very High | High | Very High | Very High | Very Low | Very Low | High |
| Downtime risk | High | High | High | High | Very Low | Very Low | Low |
| Backward compatibility | High | High | Medium | Medium | Low | Low | Medium |
| **الإجمالي** | **Very High** | **Very High** | **Very High** | **Very High** | **High** | **High** | **High** |

### 3.3 الحجم لكل مرحلة

| التحول | Investigation | Architecture design | Implementation | Data migration | Testing | Deployment |
|---|---|---|---|---|---|---|
| Modular Monolith | S | S | L | لا يوجد | M | XS |
| Hexagonal انتقائي | XS | S | M | لا يوجد | S | XS |
| RLS | S | XS (التصميم موجود في ADR-185) | M | S (policies فقط) | M | S |
| Durable agent jobs | XS | S | S | XS | S | XS |
| Cloud-ready | S | S | M | S (لا بيانات إنتاج الآن) | M | M |
| Modular AI | S | S | M | XS (أعمدة جديدة) | M | XS |
| Microservices | L | XL | XXL | XL | XXL | XL |
| DB per Service | L | XL | XXL | XL | XL | L |
| Schema per Tenant | M | M | XL | L | XL | L |
| DB per Tenant | M | L | XXL | XL | XL | XL |
| Clean شاملة | M | M | XL | لا يوجد | L | XS |
| Vertical Slice شاملة | S | M | XL | لا يوجد | L | XS |
| Micro Frontends | S | M | L | لا يوجد | L | M |

### 3.4 النطاق لكل تحول موصى به

الأعداد مقيسة من الـ imports الحالية. "—" تعني لا تغيير متوقع.

| الجانب | Modular Monolith | Hexagonal انتقائي | RLS | Durable jobs | Cloud-ready | Modular AI |
|---|---|---|---|---|---|---|
| الملفات والوحدات | 7 services تستورد `app.workers`، و13 schema تستورد services، والـ WhatsApp adapter، و`campaign_service.py`، ثم domain بعد domain | 32 ملفًا في ‎`app/`‎: منها 17 تستورد الـ queue و18 تستورد OpenAI | `app/db/session.py` والإعدادات وسكربت الأدوار، وكل قراءة عابرة للشركات يذكرها ADR-185 | نحو 8 ملفات: worker صغير، والـ runner، وrepository، وmetric، وتنبيه | ملفات النشر وnginx والـ workflow والوثائق، والكود شبه ثابت | `app/agents/orchestrator.py`، و‎`app/integrations/openai/`‎ (1,569 سطرًا)، و18 ملفًا تستوردها |
| العمليات المتأثرة | `api` و`worker` | `api` و`worker` | `api` و`worker` و`migrate` | `worker` | كلها | `worker`، وجزء من `api` |
| قاعدة البيانات | — | — | policies على 6 جداول معرفة، ثم المحادثات والرسائل | قراءة فقط، وربما index واحد | نقل القاعدة كاملة إلى خدمة مُدارة | أعمدة nullable في `agent_turns` |
| الـ APIs | — | — | — | — | — | حقول اختيارية فقط، إن عُرض النموذج البديل في الإعدادات |
| البنية التحتية | — | — | دور قاعدة ثانٍ، وsecret، وengine ثانٍ | — | كلها | — |
| الاختبارات | مسارات الاستيراد، مثل 25 ملفًا تستورد `campaign_service` | 46 ملفًا تستورد الـ queue، و34 تستورد OpenAI | التشغيل بدور التشغيل الحقيقي، و47 ملفًا تستورد models المعرفة | اختبار جديد لفقد الـ job | تجارب نشر ورجوع واستعادة | 34 ملفًا، ومجموعة تقييم بنموذج حقيقي |
| تجريدات جديدة | port للـ queue، وواجهة عامة لكل domain | port للـ queue وport للـ LLM | session للصيانة بنوع مستقل | sweeper | — | port للـ LLM، وسجل إصدارات للـ prompts |
| يُعاد استخدامه | كل منطق الأعمال | التنفيذ الحالي يصبح adapter كما هو | الـ repositories والـ composite keys وتصميم ADR-185 | أسلوب الاسترداد الموجود، والـ claim في `agent_turns` | الـ images، ودعم S3، والـ preflight | الـ RAG والأدوات والـ guardrails والـ allowance |
| يحتاج إعادة كتابة | لا شيء. تقسيم `CampaignService` فقط | لا شيء | لا شيء | `promote_due` إلى Lua | خطوات النشر وإعداد TLS | لا شيء. تقسيم ‎`answer()`‎ فقط |

### 3.5 المخاطر لكل تحول موصى به

الدرجات تقدير نوعي مبني على الكود، وليست قياسًا.

| الخطر | Modular Monolith | Hexagonal انتقائي | RLS | Durable jobs | Cloud-ready | Modular AI |
|---|---|---|---|---|---|---|
| Feature regressions | Medium: تقسيم مسار الحملات | Low | **High**: عمل خلفي يرى صفر صفوف دون خطأ | Low | Medium: اختلاف البيئة | Medium: تغير غير مقصود في الردود |
| فقد البيانات | Very Low | Very Low | Low | Very Low | Low الآن، **High** بعد أول عميل | Very Low |
| اتساق البيانات | Low | Low | Medium: sweeps لا تكمل عملها | Low: يمنع التكرار الـ claim | Low | Very Low |
| الأمن | Very Low | Very Low | Medium: دور جديد يتجاوز الـ policies | Very Low | Medium: شبكة وأسرار جديدة | Low: مزود إضافي يرى المحتوى |
| التوقف | Very Low | Very Low | Low | Very Low | Low الآن، **High** بعد أول عميل | Very Low |
| تراجع الأداء | Very Low | Very Low | Medium: غير مقيس | Low: استعلام دوري إضافي | Medium: زمن الشبكة إلى القاعدة | Low |
| فشل التكاملات | Low | Medium: شكل الـ envelope في Redis | Low | Low | Medium: دعم pgvector والأدوار | Medium: سلوك أدوات مختلف بين النماذج |
| صعوبة الرجوع | Low: commit مستقل لكل خطوة | Low | Low: migration واحدة | Very Low: إعداد يُغلق | Low قبل الإطلاق، **High** بعده | Low: إعداد يُغلق |

---

## 4. خطط التحولات الموصى بها

لكل تحول هنا: الوضع الحالي (A)، والهدف وسببه (B)، والتعقيد (C)، وملخص النطاق (D) والمخاطر (E)، والخطة على 7 مراحل مع الرجوع (F). الحجم لكل مرحلة (G) في 3.3، والنطاق الكامل في 3.4، والمخاطر بدرجاتها في 3.5.

### 4.1 Monolith → Modular Monolith

**A. الوضع الحالي.** طبقات واضحة، وdomains بالأسماء فقط. 864 import داخل الـ domains مقابل 690 بينها. 14 من 15 domain في دورة واحدة. لا شيء يمنع أي وحدة من استيراد أي وحدة.

**B. الهدف.** نفس الـ monolith ونفس القاعدة ونفس الـ image، مع:

- قواعد استيراد مفروضة في الـ CI.
- package لكل domain كبير داخل الطبقات الحالية، بواجهة عامة معلنة.
- اتجاه واحد للاعتماديات حيث يمكن.

**المطلب الذي يبرره:** الفوترة والحملات والمعرفة تتغير باستمرار وبسرعة، وقنوات جديدة مخطط لها (‎`app/channels/`‎). بدون حدود مفروضة ترتفع تكلفة كل ميزة، ولا يبقى أي خيار مستقبلي مفتوح.

**C. التعقيد:** Medium إلى High، وسببه الاقتران الموجود وليس صعوبة التقنية.

**D. النطاق.** الدفعة الأولى محددة ومعدودة: 7 services و13 schema و3 imports في الـ WhatsApp adapter و`campaign_service.py`. بعدها نقل تدريجي، domain بعد domain. لا تغيير في الـ APIs أو القاعدة أو البنية، ولا إعادة كتابة لمنطق الأعمال.

**E. المخاطر.** regressions أثناء تقسيم `CampaignService` (خطر الإرسال المزدوج هو الأهم). لا خطر على البيانات أو التوفر. الرجوع سهل لأن كل خطوة commit مستقل.

**F. الخطة.**

1. **Preparation:** إضافة أداة import contracts في الـ CI بـ baseline يسجل المخالفات الحالية ويمنع الجديدة فقط.
2. **Boundary definition:** كتابة خريطة الـ domains والاتجاهات المسموحة في ADR واحد، ومعها القاعدة الفعلية للـ SQL والـ transactions (ARCH-11).
3. **Infra/data preparation:** لا يوجد.
4. **Incremental migration:** نقل تعريفات الـ queues إلى مكان محايد، ثم نقل الثوابت المشتركة من الـ services، ثم تقسيم `CampaignService` إلى التأليف والجمهور والإرسال والتقارير، ثم تحويل domain واحد في كل مرة إلى package. الترتيب المقترح: campaigns ثم billing ثم knowledge.
5. **Integration/testing:** مجموعة الاختبارات الكاملة بعد كل خطوة، دون تغيير أي assertion.
6. **Deployment:** عادي، ولا يتطلب شيئًا خاصًا.
7. **Verification/cleanup:** تقليص الـ baseline حتى يفرغ، ثم حذفه.

**Rollback:** `git revert` لآخر خطوة. **الثقة:** High.

### 4.2 Layered → Hexagonal (انتقائي)

**A. الوضع الحالي.** ports جيدة للقنوات والدفع والبريد والتخزين. لا يوجد port للـ queue: 17 ملفًا في ‎`app/`‎ تستورد `app.workers.queue`. ولا للـ LLM: 18 ملفًا تستورد `app.integrations.openai`.

**B. الهدف.** port واحد للـ job queue تعرفه الـ services، وport واحد للـ LLM والـ embeddings. لا شيء غير ذلك.

**المطلب الذي يبرره:** الـ queue مرشحة للاستبدال إذا أثبت القياس حاجة لذلك (ARCH-13)، ووجود مزود AI بديل يحتاجه ARCH-03 وARCH-23.

**C. التعقيد:** Medium.

**D. النطاق.** 32 ملفًا في ‎`app/`‎، و46 ملف اختبار تستورد الـ queue و34 تستورد OpenAI. لا تغيير في القاعدة أو الـ API. التنفيذ الحالي يصبح adapter كما هو، بلا إعادة كتابة.

**E. المخاطر.** تغيير شكل الـ envelope في Redis يكسر jobs موجودة أثناء النشر، ولذلك يجب أن يبقى كما هو. لا خطر على البيانات.

**F. الخطة.**

1. **Preparation:** تسجيل كل استخدام حالي للـ queue والـ clients.
2. **Boundary definition:** Protocol صغير لكل منهما، من الاستخدام الفعلي فقط.
3. **Infra/data preparation:** لا يوجد.
4. **Incremental migration:** services أولًا، ثم workers، ثم الاختبارات.
5. **Integration/testing:** contract test واحد يعمل على التنفيذ الحقيقي وعلى الـ fake.
6. **Deployment:** عادي.
7. **Verification/cleanup:** منع الاستيراد المباشر بقاعدة في الـ CI.

**Rollback:** `git revert`. **الثقة:** High.

### 4.3 Shared Schema → Shared Schema مع RLS

هذا هو البديل العملي لكل من Schema per Tenant وDatabase per Tenant.

**A. الوضع الحالي.** العزل بـ filter في الـ repositories و58 composite key. لا طبقة تحتها (ARCH-09).

**B. الهدف.** RLS على 6 جداول معرفة أولًا، ثم المحادثات والرسائل. التصميم مكتوب بالفعل في ADR-185 (`DECISIONS.md:7807`).

**المطلب الذي يبرره:** العزل الإلزامي في `claude.md` §6، وطلبات عملاء Enterprise المتوقعة.

**C. التعقيد:** Medium. العائق الحقيقي سجله المشروع بنفسه: عمليات الفهرسة والقياس والحذف ولوحة المنصة تقرأ عبر الشركات **بنفس دور قاعدة البيانات**، ومع RLS سترى صفر صفوف دون أي خطأ ظاهر.

**D. النطاق.** دور ثانٍ `wasla_maintenance` وengine ثانٍ، وmigration للـ policies، وlistener يضبط الـ tenant في بداية كل transaction، وتعديل كل sweep ليستخدم الـ engine الصحيح. الـ API لا يتغير.

**E. المخاطر.**

- عمل خلفي يتوقف بصمت لأنه يرى صفر صفوف. هذا أكبر خطر.
- تكلفة إضافية على كل استعلام، وتأثير محتمل على خطة الـ vector search، ويحتاجان قياسًا.
- اتصالات إضافية على ميزانية محدودة أصلًا.

**F. الخطة.**

1. **Preparation:** حصر كل قراءة عبر الشركات. نقطة البداية هي المواضع الـ 33 المذكورة في [06](06-security-assessment.md#33-غياب-الطبقة-الثانية-arch-09).
2. **Boundary definition:** تحديد أي session مرتبطة بشركة وأيها للصيانة، بنوع مختلف في الكود.
3. **Infra/data preparation:** إنشاء الدور الثاني، ومراجعة ميزانية الاتصالات.
4. **Incremental migration:** جدول واحد، ثم بقية جداول المعرفة.
5. **Integration/testing:** تشغيل الاختبارات بدور التشغيل الحقيقي وليس بالمالك، وإعادة P-R33 لتعطي صفرًا.
6. **Deployment:** migration عادية. الـ policies تُضاف دون نقل بيانات.
7. **Verification/cleanup:** تنبيه إذا رأى أي sweep صفر صفوف على غير المعتاد.

**Rollback:** `DISABLE ROW LEVEL SECURITY` في migration واحدة. **الثقة:** Medium، لأن الأداء غير مقيس.

### 4.4 Sync → Event-Driven (محدود: agent jobs قابلة للاستعادة)

**A. الوضع الحالي.** النظام يستخدم رسائل فعلًا. الفجوة في نقطة واحدة: الـ agent job موجود في Redis فقط (ARCH-02)، بينما للوسائط والفهرسة والبريد مصدر دائم في PostgreSQL.

**B. الهدف.** أن يكون لكل رد مطلوب أثر دائم في PostgreSQL. **ليس المطلوب** event bus أو Event Sourcing.

**المطلب الذي يبرره:** الوظيفة الأساسية للمنتج هي أن يرد على العميل.

**C. التعقيد:** Low إلى Medium.

**D. النطاق.** خياران:

| الخيار | الفكرة | متى |
|---|---|---|
| **إعادة الاشتقاق (الموصى به)** | sweeper يبحث عن آخر رسالة واردة في محادثة بوضع AI، حديثة، بلا صف في `agent_turns` وبلا رد بعدها | الآن: نفس أسلوب الاسترداد الموجود للوسائط والـ inbound |
| Transactional outbox | جدول jobs يُكتب مع الرسالة، مثل البريد | إذا ظهرت أنواع jobs أخرى تحتاجه |

الملفات: worker جديد صغير، و`app/workers/runner.py`، وrepository، وmetric، وتنبيه، والـ runbook، واختبارات. لا تغيير في الـ API.

**E. المخاطر.** رد متأخر على سؤال قديم، ويعالجه حد عمر قصير ثم handoff لما تجاوزه. الرد المكرر يمنعه الـ claim الموجود في `agent_turns`.

**F. الخطة.**

1. **Preparation:** metric يعد الرسائل بلا turn، دون أي إجراء.
2. **Boundary definition:** تحديد الحد الزمني، ومتى يصبح الحل handoff بدل الرد.
3. **Infra/data preparation:** فحص الـ index المناسب للاستعلام.
4. **Incremental migration:** تفعيل الـ handoff أولًا، ثم إعادة الـ enqueue للرسائل الحديثة.
5. **Integration/testing:** اختبار يحذف الـ job من Redis بعد القبول، ويتأكد من الاستعادة ومن عدم التكرار.
6. **Deployment:** عادي، بإعداد يمكن إغلاقه.
7. **Verification/cleanup:** تحويل `promote_due` إلى Lua، وتصحيح `ARCHITECTURE.md` و`docs/BACKUP.md`.

**Rollback:** إغلاق الإعداد. **الثقة:** High.

### 4.5 Traditional Deployment → Cloud-Native (بالحد الأدنى)

**A. الوضع الحالي.** host واحد يحمل كل شيء، ولم يحدث نشر ناجح. RPO الفعلي نحو 24 ساعة (ARCH-04 حتى ARCH-06 وARCH-14).

**B. الهدف.** PostgreSQL مُدارة بـ PITR، وRedis مُدار أو على host مستقل بـ persistence، ووسائط على object storage، وTLS خارج الـ host، وstaging مطابقة، ونشر دون انقطاع. **بلا Kubernetes.**

**المطلب الذي يبرره:** الهدف المكتوب RPO 5 دقائق وRTO ساعتان (`docs/BACKUP.md:509`، `docs/BACKUP.md:510`).

**C. التعقيد:** Medium. الكود جاهز في أغلبه: images بلا حالة، وإعدادات بيئية، ودعم S3 موجود (`app/core/object_store.py:100`).

**D. النطاق.** ملفات النشر والـ workflow وnginx والـ runbook وإعدادات الاتصال. الكود شبه ثابت، ما عدا دعم TLS نحو القاعدة وRedis الذي لم يُعثر على إعداد له، ويحتاج تأكيدًا.

**E. المخاطر.**

- مزود لا يدعم pgvector 0.8.0 أو أحدث، وهو شرط لازم (`docs/DEPLOYMENT.md:794`).
- قيود المزود على إنشاء الأدوار والـ triggers.
- زمن شبكة أعلى بين التطبيق والقاعدة.
- تكلفة شهرية أعلى من host واحد.

**F. الخطة.**

1. **Preparation:** اختيار المزود بقائمة شروط: pgvector، وPITR، والأدوار، والمنطقة، والسعر.
2. **Boundary definition:** ما المُدار وما الذي يبقى في Compose.
3. **Infra/data preparation:** staging كاملة بنفس الأدوار والـ preflight.
4. **Incremental migration:** الوسائط إلى object storage، ثم القاعدة، ثم Redis.
5. **Integration/testing:** تجربة نشر ورجوع واستعادة PITR على staging، وتسجيل الزمن الفعلي.
6. **Deployment:** أول إنتاج على البنية الجديدة مباشرة.
7. **Verification/cleanup:** تصحيح مسارات ‎`/opt`‎ و‎`/srv`‎، وإزالة خطوات TLS اليدوية.

**Rollback:** قبل الإطلاق: العودة إلى Compose بلا خسارة. بعده: استعادة من PITR. **الثقة:** Medium، لأن المزود غير معروف.

### 4.6 Existing AI → Modular AI/RAG

**A. الوضع الحالي.** orchestrator قوي مع RAG هجين، لكن بمزود واحد، وprompts في الكود، وبلا إصدار مسجل، وتقييم بنموذج وهمي (ARCH-22 وARCH-23).

**B. الهدف.** port للمزود مع نموذج بديل، وإصدار لكل prompt وإعدادات agent مع كل turn، وتقييم دوري بنموذج حقيقي، وتقسيم ‎`answer()`‎ إلى خطوات مسماة.

**المطلب الذي يبرره:** الذكاء الاصطناعي هو المنتج نفسه. دون versioning لا يمكن تفسير تغير الجودة، ودون fallback يعتمد كل عميل على مزود واحد.

**C. التعقيد:** Medium.

**D. النطاق.** `app/agents/orchestrator.py`، و1,569 سطرًا في ‎`app/integrations/openai/`‎، و18 ملفًا تستوردها، وأعمدة قليلة في `agent_turns`، ومجموعة تقييم اختيارية. الـ RAG والأدوات والـ guardrails تبقى كما هي.

**E. المخاطر.** نموذج بديل بسلوك أدوات مختلف، وتكلفة التقييم، وتغير غير مقصود في الردود أثناء تقسيم ‎`answer()`‎.

**F. الخطة.**

1. **Preparation:** تسجيل hash للـ prompt والإعدادات مع كل turn.
2. **Boundary definition:** port من الاستخدام الحالي (راجع 4.2).
3. **Infra/data preparation:** أعمدة nullable في `agent_turns`.
4. **Incremental migration:** تقسيم ‎`answer()`‎، ثم نموذج بديل من نفس المزود، ثم مزود آخر إن لزم.
5. **Integration/testing:** تشغيل الأسئلة الـ 267 الموجودة بنموذج حقيقي وتسجيل خط الأساس.
6. **Deployment:** النموذج البديل خلف إعداد مغلق.
7. **Verification/cleanup:** لوحة جودة وتكلفة لكل إصدار.

**Rollback:** إغلاق الإعداد. **الثقة:** Medium.

---

## 5. تحولات غير موصى بها

### 5.1 Monolith أو Modular Monolith → Microservices

| العنصر | التقييم |
|---|---|
| **A. الوضع الحالي** | خدمة واحدة، بلا أي نداء شبكي داخلي |
| **B. الهدف وسببه** | خدمات مستقلة للقنوات والـ AI والفوترة وغيرها. **لا يوجد مطلب حالي يبررها:** لا فرق متعددة معروفة، ولا قياس حمل، ولا حتى أول نشر |
| **C. التعقيد** | Very High |
| **D. النطاق** | كل الـ 424 وحدة تقريبًا. 690 import تصبح نداءات شبكية أو events. إرسال رسالة واحدة يلمس المحادثات وجهات الاتصال والقنوات والقوالب والوسائط والاستخدام والحدود في نفس الـ session (`app/services/messaging_service.py:376`) |
| **E. المخاطر** | إرسال مزدوج أو فوترة خاطئة لأن الضمانات الحالية مبنية على transaction واحدة، وزمن أعلى، وتشغيل أصعب بكثير، ورجوع شبه مستحيل بعد فصل البيانات |
| **F. الخطة لو لزم** | 1) Modular Monolith أولًا (4.1). 2) اختيار خدمة واحدة فقط بدليل قياس، والمرشح الأنسب هو معالجة المستندات. 3) queue وstorage وtracing موزع. 4) Strangler بخدمة واحدة. 5) contract tests. 6) نشر مزدوج. 7) إزالة الكود القديم. **Rollback:** إعادة التوجيه للمسار القديم حتى الخطوة 6 |
| **البديل** | `WORKER_KINDS` يعطي فصل العمليات والتوسع المستقل **من نفس الكود اليوم** |

### 5.2 Shared Database → Database per Service

| العنصر | التقييم |
|---|---|
| **A. الوضع الحالي** | قاعدة واحدة، 190 foreign key، 68 منها بين domains |
| **B. الهدف وسببه** | قاعدة لكل خدمة. لا مبرر دون Microservices |
| **C. التعقيد** | Very High |
| **D. النطاق** | كل الجداول، وكل transaction عابرة، و7 namespaces للـ advisory locks، و37 savepoint |
| **E. المخاطر** | فقد الاتساق بين الحجز والإرسال والفوترة، والحاجة إلى Saga في مسارات تعمل اليوم بـ commit واحد |
| **F. الخطة لو لزم** | 1) حصر ملكية كل جدول. 2) منع القراءة المباشرة عبر الـ domains. 3) outbox عام. 4) نقل domain واحد. 5) مقارنة البيانات. 6) تحويل القراءة. 7) حذف القديم. **Rollback:** الكتابة المزدوجة حتى الخطوة 6 |

### 5.3 Shared Schema → Schema per Tenant

| العنصر | التقييم |
|---|---|
| **A. الوضع الحالي** | schema واحد، و55 جدولًا بـ `tenant_id` |
| **B. الهدف وسببه** | schema لكل شركة لعزل أقوى. RLS يحقق أغلب الفائدة بجزء من التكلفة |
| **C. التعقيد** | Very High |
| **D. النطاق** | عند 1,000 شركة: نحو 55,000 جدول، وكل migration تُنفذ 1,000 مرة. كل sweep وmetric يحتاج المرور على كل schema |
| **E. المخاطر** | migrations نصف مكتملة، وبطء catalog القاعدة، وتعقيد في اتصالات الـ pool |
| **F. الخطة لو لزم** | 1) أداة migrations متعددة. 2) توجيه الـ session. 3) إنشاء schema تلقائي. 4) نقل شركة تجريبية. 5) اختبار العزل. 6) نقل على دفعات. 7) حذف الصفوف القديمة. **Rollback:** لكل شركة على حدة |

### 5.4 Shared Schema → Database per Tenant

| العنصر | التقييم |
|---|---|
| **A. الوضع الحالي** | كل الشركات في قاعدة واحدة |
| **B. الهدف وسببه** | عزل كامل لعقد Enterprise. لا يوجد عقد كهذا معروف |
| **C. التعقيد** | Very High |
| **D. النطاق** | توجيه الاتصالات، والمستخدم الواحد في عدة شركات، والفوترة المركزية، وحدود Meta المشتركة بين شركات نفس الـ portfolio، ولوحة المنصة |
| **E. المخاطر** | تكلفة ثابتة لكل شركة، وصعوبة التقارير، ونسخ احتياطي متعدد |
| **F. الخطة لو لزم** | نفس 5.3 مع control plane منفصل للهوية والفوترة. **Rollback:** لكل شركة على حدة |
| **البديل** | instance كامل منفصل لعميل Enterprise واحد من نفس الـ image. لا يحتاج أي تغيير في الكود |

### 5.5 Layered → Clean Architecture شاملة

| العنصر | التقييم |
|---|---|
| **A. الوضع الحالي** | اتجاه عام سليم، والـ ORM models هي الـ domain model |
| **B. الهدف وسببه** | domain مستقل تمامًا. لا يوجد مطلب لاستبدال PostgreSQL، والنظام يعتمد عمدًا على إمكاناتها |
| **C. التعقيد** | High |
| **D. النطاق** | 124 service و41 repository و50 ملف db، مع entities وmappers جديدة لـ 70 جدولًا |
| **E. المخاطر** | أخطاء mapping في الفوترة والإرسال، وكود أكثر دون فائدة ظاهرة للمستخدم |
| **F. الخطة لو لزم** | domain واحد كتجربة، ثم تقييم الفائدة قبل أي تعميم. **Rollback:** `git revert` |
| **البديل** | 4.2 يعطي الفائدة العملية في المكانين المهمين |

### 5.6 Layered → Vertical Slice شاملة

| العنصر | التقييم |
|---|---|
| **A. الوضع الحالي** | Package-by-Layer |
| **B. الهدف وسببه** | كل ميزة في مكان واحد. الفائدة حقيقية، لكن النقل الشامل دفعة واحدة غير مبرر |
| **C. التعقيد** | High |
| **D. النطاق** | نقل 424 وحدة وتغيير الاستيراد في أغلب 541 ملف اختبار |
| **E. المخاطر** | تعارضات مع كل branch مفتوح، وضياع قابلية تتبع التاريخ |
| **F. الخطة لو لزم** | ضمن 4.1: domain واحد في كل مرة. **Rollback:** `git revert` |

### 5.7 الواجهة → Micro Frontends

| العنصر | التقييم |
|---|---|
| **A. الوضع الحالي** | ثلاثة تطبيقات مستقلة البناء والنشر فعلًا، بحدود مفروضة بـ ESLint. ليست "tightly coupled" |
| **B. الهدف وسببه** | أجزاء مستقلة داخل نفس الصفحة. لا فرق متعددة تحتاجها |
| **C. التعقيد** | High |
| **D. النطاق** | مشاركة الـ token الموجود في الذاكرة، واتصال SSE الواحد، والترجمة، والتصميم |
| **E. المخاطر** | حجم تحميل أكبر، وتكرار React، وثغرات في مشاركة الجلسة |
| **F. الخطة لو لزم** | فصل route كامل كتطبيق مستقل بدل التركيب داخل الصفحة. **Rollback:** إعادة الـ route للتطبيق الأصلي |

---

## 6. تحولات لا تنطبق

| التحول | السبب |
|---|---|
| Microservices → Modular Monolith | لا توجد microservices. الدليل في [03](03-architecture-analysis.md#11-الأدلة) |
| Microservices → Traditional Monolith | نفس السبب |
| Distributed Monolith → Modular Monolith | `api` و`worker` من نفس الكود، ولا ينادي أحدهما الآخر عبر الشبكة |

---

## 7. الترتيب والاعتماديات

</div>

```mermaid
flowchart LR
    jobs["4.4 Durable agent jobs"] --> launch["First production launch"]
    cloud["4.5 Cloud-ready platform"] --> launch
    contracts["4.1 Import contracts in CI"] --> ports["4.2 Queue and LLM ports"]
    contracts --> packages["4.1 Domain packages"]
    ports --> ai["4.6 Modular AI"]
    cloud --> rls["4.3 RLS backstop"]
    launch --> rls
    packages --> review["Re-evaluate extraction with measurements"]
    launch --> review
```

<div dir="rtl">

1. **قبل الإطلاق:** 4.4 و4.5، والخطوة الأولى من 4.1 (فحص الـ CI فقط).
2. **بعد الإطلاق مباشرة:** 4.2 ثم 4.6.
3. **بالتوازي مع الميزات:** بقية 4.1، domain بعد domain.
4. **بعد الاستقرار:** 4.3، لأنه يحتاج دور قاعدة بيانات ثانيًا ومراقبة تعمل فعلًا.
5. **لا تبدأ أي تحول من القسم 5** قبل وجود قياس يطابق المؤشرات في [10-recommendations.md](10-recommendations.md#6-متى-يُعاد-النظر-في-الخيار-c).

</div>
