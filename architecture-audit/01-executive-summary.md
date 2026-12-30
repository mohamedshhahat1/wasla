<div dir="rtl">

# 01 — الملخص التنفيذي

**المشروع:** Wasla، منصة SaaS متعددة الـ tenants لموظفي ذكاء اصطناعي على WhatsApp.
**النسخة المفحوصة:** commit `dd51ea3` بتاريخ 2026-11-22 على branch `worktree-billing-google-auth`.
**تاريخ التدقيق:** 2026-12-30.
**طبيعة العمل:** تحليل فقط. لم يُعدَّل أي كود أو إعداد أو dependency أو migration أو اختبار. الملفات الوحيدة المضافة هي محتويات ‎`architecture-audit/`‎.

---

## 1. الخلاصة

1. **ما هو النظام فعلًا:** هو **Monolith واحد** مكتوب بـ Python، منظم على شكل طبقات (Layered، Package-by-Layer)، ويعمل بنفس الـ image كعمليتين رئيسيتين: `api` و`worker`، فوق PostgreSQL واحدة وRedis واحد. حوله ثلاث واجهات frontend منفصلة البناء. **ليس Microservices، وليس Distributed Monolith.**
2. **هل هو مناسب؟** نعم. الشكل العام مناسب لحجم المنتج ومرحلته. لا يوجد في المشروع ما يبرر Microservices أو Kubernetes الآن.
3. **جودة التنفيذ:** أعلى من المعتاد لمشروع كُتب أساسًا بأدوات AI، خصوصًا في الـ idempotency وسلامة الإرسال والفوترة والاختبارات. نقاط الضعف الحقيقية في ثلاثة مواضع: **التشغيل** (لم يُنشر قط)، و**حالات الفشل** (رسائل قد تبقى بلا رد)، و**حدود الـ modules** (موجودة بالأسماء وغير مفروضة).
4. **لا توجد مشكلة Critical مؤكدة، ولم يُعثر على تسريب بيانات بين الـ tenants.** توجد 8 مشكلات High يجب إغلاقها قبل أول إطلاق.
5. **التوصية:** الخيار B، أي **Modular Monolith بحدود مفروضة آليًا**، مع تقوية التشغيل، ويُنفَّذ تدريجيًا بعد إصلاحات الخيار A. التفاصيل في [10-recommendations.md](10-recommendations.md).

---

## 2. التصنيف النهائي

| البعد | التصنيف | الثقة |
|---|---|---|
| التطبيق | Monolith متعدد العمليات (`api` + `worker` من image واحدة) | عالية |
| تنظيم الكود | Layered + Package-by-Layer، مع Ports & Adapters عند الحواف الخارجية فقط | عالية |
| الـ modularity | Modular Monolith **جزئي**: الـ domains واضحة بالأسماء، وغير مفصولة في الاعتماديات | عالية |
| التواصل | REST متزامن + معالجة غير متزامنة عبر Redis queues وجداول PostgreSQL + SSE للواجهة | عالية |
| البيانات | قاعدة واحدة، Shared-Schema multi-tenancy بعمود `tenant_id`، بلا RLS | عالية |
| النشر | Docker Compose على host واحد. **لم يحدث أي نشر ناجح حتى الآن** | عالية |
| الواجهة | Next.js (web وconsole) + Astro (marketing)، والبيانات تُجلب من المتصفح مباشرة | عالية |
| الـ AI | LLM orchestration بـ tool calling + Hybrid RAG + Human handoff، بـ agent واحد لكل رد | عالية |

المصفوفة الكاملة لكل الأنماط المطلوبة موجودة في [03-architecture-analysis.md](03-architecture-analysis.md#8-مصفوفة-التصنيف-الكاملة).

---

## 3. المشروع بالأرقام

كل الأرقام مقيسة من الـ repository نفسه، وليست منقولة من الـ README.

| المؤشر | القيمة |
|---|---|
| ملفات متتبَّعة في Git | 1,903 |
| وحدات backend في ‎`app/`‎ | 424 وحدة، نحو 87,133 سطر كود دون التعليقات |
| كود اختبارات Python | 608 ملفات، نحو 204,945 سطرًا |
| اختبارات backend | 5,831 test function (unit 2,166، integration 3,645، e2e 9، real provider 11 اختيارية) |
| تغطية اختبارات backend | 92% من الـ statements، من آخر تشغيل CI على `dd51ea3` |
| اختبارات frontend | 590 حالة Vitest، و170 اختبار Playwright |
| جداول قاعدة البيانات | 70 جدولًا، منها 55 تحمل `tenant_id` |
| Alembic migrations | 143 |
| API routes | 273 |
| ADRs | 227 عنوانًا في `DECISIONS.md`، حتى ADR-204 |
| Alert rules | 91 مع اختبارات `promtool` |

---

## 4. المشكلات ذات الأولوية High

السجل الكامل (32 مشكلة) في [08-technical-debt.md](08-technical-debt.md#4-سجل-المشكلات).

| المعرف | المشكلة | لماذا تهم | طريقة التحقق |
|---|---|---|---|
| ARCH-01 | فتح الـ inbox في نحو 20 workspace يستنزف Redis pool الخاص بعملية الـ API | تتوقف معها عمليات refresh وlogout وتسليم الرسائل للـ queue | probe محلي + كود |
| ARCH-02 | الـ agent job إذا فُقد من Redis لا يُستعاد ولا يظهر في أي تنبيه | رسالة عميل تبقى بلا رد دون أن يعرف أحد | probe للحالة + كود |
| ARCH-03 | تعطل OpenAI يترك العميل بلا رد، والمحادثة لا تتحول إلى موظف | كل رسالة تصل أثناء العطل تضيع عمليًا | كود + runbook المشروع |
| ARCH-04 | النظام لم يُنشر قط، ولا توجد staging، ومسار النشر لا يكتمل على host جديد | أول إطلاق سيكون أول تجربة حقيقية | سجل GitHub + probe |
| ARCH-05 | إعداد TLS على الـ host كما هو موثق يُمحى في النشر التالي | يعود الـ API إلى إعداد بلا HTTPS | كود |
| ARCH-06 | host واحد وPostgreSQL واحدة وRedis واحد، وRPO الفعلي نحو 24 ساعة | أي عطل في الـ host يوقف كل شيء | كود + docs |
| ARCH-07 | ثغرة معروفة HIGH في `pypdf`، وsecurity workflow فاشل باستمرار | المكتبة تقرأ ملفات يرفعها المستخدمون، وفحص الـ image سيرفض أي إصدار بها | سجل GitHub + كود |
| ARCH-08 | حسابات طاقم المنصة بلا MFA ولا إعادة تأكيد هوية ولا rate limit | هذه الحسابات ترى كل الشركات وتتحكم في الفوترة | route census + كود |

---

## 5. ما يجب الحفاظ عليه

هذه أجزاء قوية ومقصودة، وأي إعادة هيكلة يجب ألا تكسرها:

- **بروتوكول الإرسال (ADR-093):** النية تُحفظ أولًا، ثم الطلب، ثم الاتصال بـ Meta بلا transaction مفتوحة، والنتيجة غير المؤكدة لا تُعاد. هذا يمنع إرسال الرسالة مرتين.
- **الـ event log والـ idempotency** في استقبال WhatsApp، مع savepoint لكل event.
- **التحقق من العضوية في كل request** من قاعدة البيانات، وليس من الـ token وحده.
- **`TenantScopedRepository`** الذي يفرض الـ filter، مع اختبارات عزل صريحة.
- **ضوابط الـ tools في الـ AI:** إعادة قراءة الصلاحية لحظة التنفيذ، وحد أقصى للجولات والاستدعاءات، وسجل لكل استدعاء.
- **سلامة الفوترة في قاعدة البيانات:** triggers للأسعار والنسخ والفواتير، وaudit log لا يستطيع التطبيق تعديله.
- **الـ supply chain:** dependencies بـ hashes، وGitHub Actions مثبتة بـ commit SHA، ونشر بالـ digest.
- **الاختبارات والـ ADRs:** حجمها وتفصيلها أهم أصل يجعل إعادة الهيكلة ممكنة بأمان.
- **صفر module cycles** في الـ imports عند تحميل الوحدات، وmypy بوضع strict.

---

## 6. تقييم مختصر لكل بُعد

التقييم نوعي ومبني على الأدلة في المستندات الأخرى. لم تُستخدم درجات رقمية لأنها توحي بدقة غير موجودة.

| البعد | التقييم | السبب المختصر |
|---|---|---|
| Correctness وidempotency | قوي | بروتوكول إرسال موثق ومختبَر، وevent log، وleases |
| Testability | قوي | 5,831 اختبارًا بتغطية 92%، وكل المزودين الخارجيين قابلون للاستبدال في الاختبار |
| Security (التطبيق) | جيد | authn/authz متينة، والناقص MFA للطاقم وRLS |
| Security (التشغيل) | يحتاج عملًا | CVE مفتوحة، TLS غير مفعّل، `main` غير محمي |
| Separation of concerns | متوسط | الطبقات موجودة، لكن SQL والـ transactions خارج مكانها الموثق |
| Modularity | متوسط | 44% من الـ imports بين وحدات الـ domains تذهب إلى domain آخر |
| Reliability | متوسط | الإرسال ممتاز، وحالات فقدان الـ job وتعطل الـ AI ناقصة |
| Scalability | غير مقيسة | لا يوجد load test على النظام كاملًا، وتوجد حدود واضحة بالقراءة |
| Observability | جيد في backend، ضعيف في frontend | 91 rule، وtracing مغلق، ولا error reporting في المتصفح |
| Deployment وoperations | ضعيف | لا نشر ناجح، ولا staging، وانقطاع قصير مع كل إصدار |

---

## 7. إجابات الأسئلة النهائية

| السؤال | الإجابة |
|---|---|
| ما المعمارية المنفذة فعلًا؟ | Layered Monolith متعدد العمليات، بـ shared schema، وmessage-driven في الخلفية |
| هل هي مناسبة للمشروع؟ | نعم، مع تقوية التشغيل والحدود الداخلية |
| هل يحتاج المشروع تحولًا كاملًا؟ | لا |
| أكثر التحولات فائدة؟ | 1) إصلاح مسار الـ AI turn، 2) جاهزية النشر، 3) حدود الـ modules، 4) RLS كطبقة ثانية |
| أي التحولات غير ضروري؟ | Microservices، DB per Service، Schema/DB per Tenant، Micro Frontends، Clean Architecture شاملة |
| ماذا يُحفظ؟ | القسم 5 أعلاه |
| ماذا يُعاد تنظيمه؟ | `CampaignService`، الـ queue port، اعتماد `schemas` على `services`، والـ SQL خارج الـ repositories |
| ماذا يُستبدل لاحقًا؟ | PostgreSQL/Redis على نفس الـ host بخدمات مُدارة، وRedis lists كـ queue إذا أثبت القياس أنها لا تكفي |

الإجابات المفصلة وأسبابها في [10-recommendations.md](10-recommendations.md#5-التوصية-النهائية).

---

## 8. حدود هذا التدقيق

- لم تُشغَّل مجموعة الاختبارات ولا الـ linters ولا الـ builds في هذا التدقيق. حالة الـ CI مأخوذة من GitHub.
- لم يُختبر النظام تحت حمل، ولم يُجرَ penetration test.
- لا توجد بيئة إنتاج أو staging يمكن فحصها.
- التجارب المحلية التي أُجريت محددة بالاسم في [08-technical-debt.md](08-technical-debt.md#5-التجارب-التي-أجريت)، وكل ما عداها قراءة للكود والإعدادات.
- قائمة ما يحتاج تحقيقًا إضافيًا في [10-recommendations.md](10-recommendations.md#7-المجهول-وما-يحتاج-تحقيقًا-إضافيًا).

---

## 9. وسوم الأدلة المستخدمة في كل المستندات

| الوسم | معناه |
|---|---|
| **تشغيل** | تم التأكد منه بتجربة محلية أو بأمر قراءة فعلي (Git أو GitHub أو تحليل آلي للكود) |
| **كود** | تم التأكد منه بقراءة الكود أو الإعدادات |
| **خطر محتمل** | استنتاج من الكود لم يُقَس، ويحتاج load test أو profiling |
| **قياس المشروع** | رقم سجله المشروع في وثائقه، ولم يُعَد قياسه هنا |
| **غير معروف** | لا توجد أدلة كافية |

---

## 10. خريطة المستندات

| الملف | المحتوى |
|---|---|
| [02-project-inventory.md](02-project-inventory.md) | الجرد التقني: التقنيات، الوحدات، الـ routes، الـ workers، والبنية التحتية، وما فُحص وما لم يُفحص |
| [03-architecture-analysis.md](03-architecture-analysis.md) | التصنيف، الطبقات، الـ domains، الـ frontend، الـ AI، والمصفوفة الكاملة |
| [04-system-design-analysis.md](04-system-design-analysis.md) | HLD وLLD، التواصل، البيانات، النشر، الـ scalability والأداء والسعة |
| [05-design-patterns.md](05-design-patterns.md) | جرد الـ design patterns بمواقعها وجودتها |
| [06-security-assessment.md](06-security-assessment.md) | الأمن وعزل الـ tenants |
| [07-reliability-assessment.md](07-reliability-assessment.md) | الاعتمادية وسلوك النظام عند تعطل كل مكوّن |
| [08-technical-debt.md](08-technical-debt.md) | صحة المعمارية وسجل المشكلات الكامل |
| [09-migration-feasibility.md](09-migration-feasibility.md) | جدوى كل تحول معماري وخطته |
| [10-recommendations.md](10-recommendations.md) | الخيارات الثلاثة، والتوصية، وخارطة الطريق، والمجهول |
| [diagrams/current-architecture.mmd](diagrams/current-architecture.mmd) | المعمارية الحالية |
| [diagrams/data-flow.mmd](diagrams/data-flow.mmd) | مسار الرسالة من العميل إلى الرد |
| [diagrams/deployment-architecture.mmd](diagrams/deployment-architecture.mmd) | طوبولوجيا النشر كما هي في الملفات |

</div>
