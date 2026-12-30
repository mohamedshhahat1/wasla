<div dir="rtl">

# 12 — المرحلة 0: شبكة الأمان المعمارية

ينفّذ هذا العمل المرحلة 0 من [‎11-target-architecture-validation.md‎](11-target-architecture-validation.md#161-المراحل)، ولا شيء من المرحلة 1: لم يُنقل أي ملف، ولم يُنشأ أي module، ولم يتغير الـ API ولا مخطط القاعدة ولا الـ migrations.

**الخلاصة:** المهام الخمس منفّذة، والاختبارات ناجحة محليًا. المتبقي شرط واحد لا يتحقق محليًا: **تشغيل GitHub Actions نفسه**، لأن الـ branch لم يُدفع إلى المستودع البعيد.

| المهمة | الحالة | الدليل |
|---|---|---|
| A. القواعد R1–R14 والـ baseline وخريطة الملكية | **PASS** | [القسم 1](#1-القواعد-والـ-baseline) |
| B. تسجيل الـ models صراحةً | **PASS** | [القسم 2](#2-تسجيل-الجداول) |
| C. تفكيك `app/repositories/__init__.py` | **PASS** | [القسم 3](#3-باقي-المهام) |
| D. الاختباران المرتبطان بمسار المصدر | **PASS** | [القسم 3](#3-باقي-المهام) |
| E. الـ API والـ worker في job الـ Docker | **PARTIAL** | السكربت نجح محليًا على الـ image، والـ job لم يعمل بعد على GitHub |

| | |
|---|---|
| الـ branch | `refactor/phase-0-architecture-safety-net`، في worktree مستقل |
| يبدأ من | `cbb5430`، رأس `worktree-billing-google-auth` |
| الفرق عن الكود المُدقَّق `dd51ea3` | مستندات داخل ‎`architecture-audit/`‎ فقط |

---

## 1. القواعد والـ baseline

pytest وAST فقط، بلا أي package جديدة. الكود في ‎`tests/architecture/`‎، والاختبارات في ‎`tests/unit/test_architecture_*.py`‎، فتدخل الـ CI بلا تعديل على الـ shards.

| الملف | الوظيفة |
|---|---|
| `tests/architecture/ownership.json` | خريطة مؤقتة من ملحقي أ وب: مالك كل ملف من الـ 424، ومالك 291 رمزًا ستخرج من ملفاتها. كل خطوة نقل تحذف أسطرها |
| `tests/architecture/imports.py` | R1–R6 وR9 وR11 وR13 |
| `tests/architecture/data_access.py` | R7 وR8 وR10 وR12 وR14 |
| `tests/architecture/baseline.json` | المخالفات الحالية، واحدة واحدة |
| `tests/architecture/baseline.py` | المقارنة، والحد الأقصى لكل قاعدة |

### 1.1 حالة كل قاعدة

| القاعدة | المخالفات اليوم | الحالة | مقارنة بالتدقيق |
|---|---|---|---|
| R1 — `shared` لا يعرف أي module | 0 | مفروضة | صفر في الاثنين |
| R2 — الاتجاه إلى أسفل، والأزواج الـ 85 | 73 | مفروضة بـ baseline | نفس الـ 27 زوجًا |
| R3 — لا نقطة تشغيل ولا workflow من module | 3 | مفروضة بـ baseline | نفس الأزواج الثلاثة |
| R4 — لا استيراد للحلقة الخارجية من الداخل | 145 | مفروضة بـ baseline | 116 منها schemas إدارة الفوترة (SC-7) |
| R5 — الاستيراد من `public` فقط | 0 | **جاهزة، وتعمل لكل module من لحظة إضافة `public.py` له** | حسب نص القاعدة: «بعد مرحلة الـ public» |
| R6 — الـ repository خاص بمالكه | 128 | مفروضة بـ baseline | نفس الـ 48 زوجًا |
| R7 — المالك وحده يكتب الجدول | 120 | مفروضة بـ baseline | نفس الـ 18 جدولًا |
| R8 — القراءة عبر الشركات في أماكن مسماة | 60 | مفروضة بـ baseline | لم يعدّها التدقيق |
| R9 — لا يُستورد الـ workflow | 5 | مفروضة بـ baseline | 3 منها هي نفسها R3 |
| R10 — حدود الـ transaction | 52 في 19 ملفًا | مفروضة بـ baseline | 18 ملفًا في التدقيق. لم يسمِّها التدقيق، فلا يمكن تحديد الملف الزائد |
| R11 — تسجيل الـ models صراحةً | 0 | مفروضة | أُصلحت في هذه المرحلة |
| R12 — ‎`get_settings()`‎ عند الأطراف | 13 في 12 ملفًا | مفروضة بـ baseline | 11 service و`app/channels/registry.py` |
| R13 — ملفات القواعد خالصة | 0 | مفروضة | الـ 13 ملفًا تحققها |
| R14 — الـ SQL عند مالكه | 277 | مفروضة بـ baseline | نفس الـ 39 ملف service، ونفس الـ 57 جملة في `platform` |
| **المجموع** | **876** | | 826 سطرًا، لأن السطر المتكرر يُكتب بعدده |

**لماذا تختلف أعداد R2 وR6 عن 129 و379؟** التدقيق عدّ كل موضع استعمال. والـ baseline يعدّ كل اعتمادية مرة لكل ملف ورمز، لأن المطلوب سطر واحد يُحذف عند الإصلاح. الأزواج متطابقة.

### 1.2 كيف يمنع الـ baseline الزيادة

- مخالفة جديدة: **تفشل**، والرسالة تذكر القاعدة والملف والرمز.
- مخالفة أُصلحت وبقيت في القائمة: **تفشل أيضًا**.
- لا يوجد أمر يضيف مخالفة. الإضافة تحتاج تعديل ملفين باليد: القائمة، و`CEILINGS`.
- ملف جديد بلا مالك: **خطأ**، وليس استثناءً صامتًا.
- أداة العمل اليومية: `python -m tests.architecture.baseline`، ومعها ‎`--prune`‎ لحذف ما أُصلح.

جُرّب هذا على الكود الحقيقي: استيراد إلى أعلى، و‎`commit()`‎ جديد، ومخالفة أُصلحت بلا حذف، وحذف سطر التسجيل. فشلت الأربعة كما يجب. ولكل قاعدة أيضًا اختبارات على كود مصطنع بشكل التقسيمة النهائية، فهي معروفة أنها ترى قبل النقل وبعده.

---

## 2. تسجيل الجداول

كل عملية تستعمل القاعدة تستورد `app.db.models` بنفسها. `tests/unit/test_model_registration.py` يشغّل كل ملف في **عملية مستقلة**، ويقارن جداولها بالـ 70.

| المجموعة | العدد | الملفات |
|---|---|---|
| نقاط التشغيل | 6 | `app.main`، `app.serve`، `app.platform.roles`، `app.workers.runner`، `app.workers.health`، `app.workers.queues` |
| السكربتات | 7 | `db_preflight`، `omnichannel_invariants`، `provision_runtime_db_role`، `rag_invariants`، `rag_triage`، `read_messaging_limits`، `schema_catalog` |
| عمليات الاختبار | 9 | 7 في ‎`tests/e2e_stack/`‎، واثنتان ‎`*_child.py`‎ في ‎`tests/integration/`‎ |

- `from app.db.models.billing import …` **لا يكفي** عند الاختبار: يعمل اليوم بالصدفة ويتوقف عند نقل الملف.
- أي ملف جديد فيه `__main__` يُعامل كعملية قاعدة بيانات حتى يُكتب سبب استثنائه.
- `pdf_extract_child` و`office_extract_child` مستثنيان عن قصد: يقرآن ملفًا غير موثوق تحت حد ذاكرة، ولا يفتحان القاعدة.

---

## 3. باقي المهام

**C. الـ repositories.** `app/repositories/__init__.py` فارغ تمامًا (0 bytes). 14 ملفًا كانت تعتمد عليه، وتستورد الآن من الملف الفعلي. لم يُنقل أي repository.

**D. الاختباران.** يصلان الآن إلى الكود عبر نظام الاستيراد (`tests/app_modules.py`)، ويسمّيان الملفات بما تعرّفه لا بمكانها. وفحص الأقفال صار أقوى: يرى القيمة مهما كانت طريقة كتابتها، ويتأكد أولًا أنه وجد السجل نفسه.

**E. الحاوية.** `scripts/ci_container_smoke.sh` يعمل في job الـ Docker بعد فحص liveness الموجود، ويمكن تشغيله محليًا. كل شيء فيه عبر `scripts/entrypoint.sh`:

1. الـ API يطبّق الـ migrations، ثم يصير live ثم ready.
2. `worker-health` **يفشل** قبل وجود worker، فنجاحه بعد ذلك له معنى.
3. الـ worker يبدأ، وكل حلقاته تنبض.
4. `queues status` يعرض الـ queues الثلاثة.
5. الاثنان يتوقفان بـ SIGTERM برمز خروج 0، ويسجّلان نهاية الإغلاق.

---

## 4. الاختبارات

شُغّلت على Windows بـ Python 3.12 والإصدارات المثبتة في الـ lock، بحاويات PostgreSQL وRedis وMinIO خاصة بهذه المرحلة. `uvloop` وحدها غير متاحة على Windows.

| الفحص | النتيجة |
|---|---|
| Ruff، وBlack، و‎`mypy app tests`‎ | ناجحة |
| المجموعة الكاملة على قاعدة من الـ models | 8,774 اختبارًا: **8,751 ناجحًا، 0 فشل**، 23 متخطى |
| integration وe2e على قاعدة من الـ migrations | 4,292 ناجحًا، 0 فشل، 100 متخطى |
| upgrade ثم downgrade ثم upgrade، و`db_preflight verify`، و`alembic check` | ناجحة، بلا فرق |
| `tests/integration/test_schema_parity.py` | 4 ناجحة، 0 متخطى |
| `tests/unit/test_openapi_export.py` | ناجح، والعقد مطابق |
| فحص البيانات المتبقية (AI والأدوات) | 360 ناجحًا، 0 متخطى |
| القواعد والتسجيل وOpenAPI على Linux بالـ lock كاملًا | 167 ناجحًا |
| فحص الحاوية على image مبنية من هذا الـ branch | ناجح مرتين |
| `migrate`، و`platform-role list`، والسكربتات المعدّلة، من الـ image | ناجحة |

**المتخطى** كله بأسباب يقبلها الـ CI، أو يخص Windows:

- 93 تحتاج object store، وهو غير موجود في job الـ migrations أصلًا. تعمل في المجموعة الأولى.
- 2 تحتاج إصدارًا قديمًا من pgvector (اختيارية).
- 5 لإشارات الإيقاف، لا تعمل على Windows. **نجحت على Linux**، ومعها اختبار الـ filesystem الصغير.
- 11 اختبارًا لمزوّد حقيقي، تحتاج `OPENAI_API_KEY` (اختيارية).
- 4 في `test_schema_parity.py` على قاعدة الـ models. لا معنى لها هناك، ونجحت على قاعدة الـ migrations.

التغطية: 92%.

`python -m scripts.ci_shards verify` أكد أن كل اختبار نُفّذ **مرة واحدة بالضبط**: 8,774 و4,392.

**الأوامر:**

</div>

```bash
ruff check . && black --check . && mypy app tests
python -m scripts.ci_shards files --suite model --shards 4 --index N        # then pytest --cov=app on them
python -m scripts.ci_shards files --suite migrations --shards 4 --index N   # with WASLA_TEST_SCHEMA=migrations
alembic upgrade head && alembic downgrade base && alembic upgrade head
python -m scripts.db_preflight verify && alembic check
pytest tests/integration/test_schema_parity.py -rs
docker build --target runtime -t wasla:p0-ci . && scripts/ci_container_smoke.sh wasla:p0-ci
```

<div dir="rtl">

**فشل بيئي ظهر أثناء العمل، وليس من الكود:**

- أول تشغيل للمجموعة أُوقف: متغير `WASLA_TEST_REDIS_URL` لم يكن مضبوطًا محليًا.
- `test_two_hundred_streams_on_one_process` فشل مرة تحت ضغط خمس مجموعات متوازية على Windows، ونجح وحده على Linux على هذا الـ branch وعلى الكود الأصلي. وتكرر الفشل مرة ثانية تحت الضغط، ثم نجح على Windows أيضًا وحده، في النسختين. النتيجة أعلاه من تشغيل على جهاز هادئ. هذا الاختبار حساس للضغط، وليس جديدًا (الخطر 15 في التدقيق).

---

## 5. حدود معروفة

- **الـ CI على GitHub لم يعمل.** الـ branch لم يُدفع، حسب التعليمات. كل job له مقابل نُفّذ محليًا، ما عدا `monitoring` وworkflows الواجهة والأمان، ولم تتغير ملفاتها. الاستثناء: سكربتات ‎`tests/e2e_stack/`‎ أُضيف إليها سطر استيراد واحد، واختُبر استيرادها فقط لا الـ stack كله.
- **R7 حد أدنى.** يرى الكتابة حين يُعرف نوع الكائن من annotation أو استعلام أو constructor. الكتابة عبر قيمة بلا نوع معلن لا تُرى. وصل إلى نفس جداول التدقيق الـ 18.
- **R8 يفحص النص لا المعنى:** استعلام على جدول شركات بلا شرط على `tenant_id`. بعض الـ 60 قراءات سليمة بمعرّف فريد. ليست قائمة ثغرات.
- **الشطر الثاني من R6** (الـ models المعلنة في استعلام غيرها) يبدأ مع `public.py` عبر R5، لأنه لا توجد models معلنة بعد.
- **الـ package `app.db.models` ما زال يستورده 14 ملفًا داخليًا.** هذا مسموح اليوم، ويجب أن يتغير مع النقل حتى لا تعود الدورة ([القسم 8.1](11-target-architecture-validation.md#81-إجابات-الأسئلة-السبعة)). لا قاعدة من الـ 14 تغطيه نصًا.

---

## 6. الملفات المعدّلة

54 ملفًا، ومعها هذا التقرير. ‎`+`‎ ملف جديد.

| المهمة | الملفات |
|---|---|
| **C** — الـ repositories | `app/api/dependencies.py`، `app/repositories/__init__.py`، `app/services/account_service.py`، `app/services/auth_service.py`، `app/services/invitation_service.py`، `app/services/membership_service.py`، `app/services/password_reset_service.py`، `app/services/workspace_service.py`، `tests/integration/test_auth_remediation_concurrency.py`، `tests/integration/test_authorization.py`، `tests/integration/test_membership_revocation.py`، `tests/integration/test_refresh_reuse.py`، `tests/integration/test_webhook_payload_retention.py`، `tests/integration/test_whatsapp_persistence.py`، `tests/unit/test_repositories.py` |
| **D** — الاختباران | + `tests/app_modules.py`، `tests/integration/test_contact_detail.py`، `tests/unit/test_advisory_lock_namespaces.py` |
| **B** — التسجيل | `app/main.py`، `app/platform/roles.py`، `app/serve.py`، `app/workers/health.py`، `app/workers/queues.py`، `app/workers/runner.py`، `scripts/db_preflight.py`، `scripts/omnichannel_invariants.py`، `scripts/provision_runtime_db_role.py`، `scripts/rag_invariants.py`، `scripts/rag_triage.py`، `scripts/read_messaging_limits.py`، `scripts/schema_catalog.py`، `tests/e2e_stack/billing_states.py`، `tests/e2e_stack/customer_states.py`، `tests/e2e_stack/gate_states.py`، `tests/e2e_stack/inbox_states.py`، `tests/e2e_stack/knowledge_states.py`، `tests/e2e_stack/seed.py`، `tests/e2e_stack/team_states.py`، `tests/integration/interrupted_collection_child.py`، `tests/integration/interrupted_upload_child.py`، + `tests/unit/test_model_registration.py` |
| **A** — القواعد | + `tests/architecture/__init__.py`، + `tests/architecture/baseline.json`، + `tests/architecture/baseline.py`، + `tests/architecture/data_access.py`، + `tests/architecture/imports.py`، + `tests/architecture/ownership.json`، + `tests/architecture/ownership.py`، + `tests/architecture/processes.py`، + `tests/architecture/source.py`، + `tests/unit/test_architecture_detection.py`، + `tests/unit/test_architecture_rules.py` |
| **E** — الحاوية | `.github/workflows/ci.yml`، + `scripts/ci_container_smoke.sh` |

---

## 7. حالة الإكمال

| # | المعيار | الحالة |
|---|---|---|
| 1 | القواعد والـ baseline | PASS |
| 2 | خريطة الملكية | PASS |
| 3 | التسجيل صريح | PASS |
| 4 | اختبارات العمليات المستقلة | PASS |
| 5 | إزالة إعادة التصدير | PASS |
| 6 | الاختباران | PASS |
| 7 | Docker يفحص الـ API والـ worker | PASS محليًا |
| 8 | OpenAPI وschema parity | PASS |
| 9 | jobs الـ CI خضراء | **BLOCKED**: يحتاج push |
| 10 | التوثيق | PASS |

**القرار: PARTIAL.** التنفيذ كامل، ولا يبقى إلا تشغيل الـ CI على GitHub. المرحلة 1 لم تبدأ، وتحتاج مراجعة وموافقة مستقلة.

</div>
