<div dir="rtl">

# 14 — المرحلة 1: نقل الـ backend إلى الـ 20 module

ينفّذ هذا العمل المرحلة 1 من [‎11-target-architecture-validation.md‎](11-target-architecture-validation.md#162-خطوات-المرحلة-1)، ولا شيء من المرحلة 2. الكود نفسه انتقل إلى أماكنه الجديدة: بلا port ولا `public.py` ولا تقسيم class. ولم يتغير الـ API ولا قاعدة البيانات. وفي الـ migrations تغيّر سطرا استيراد في واحدة قديمة، بموافقتك ([القسم 5](#5-قرارك-الملفان-الأخيران)).

**الخلاصة:** الخطوات الـ 17 منفّذة في 24 commit، وبعدها انتقل آخر ملفين بموافقتك. **الـ 400 ملف كلها في أماكنها النهائية.** الاختبارات ناجحة محليًا وعلى GitHub Actions: كل الـ 18 job خضراء على `7b4f909` (التشغيل [53022562227](https://github.com/mohamedshhahat1/wasla/actions/runs/53022562227)).

| | |
|---|---|
| الـ branch | `refactor/phase-1-modular-monolith-migration`، في worktree مستقل: ‎`../Wasla-phase-1`‎ |
| يبدأ من | `1534e19`، رأس `fix/waves-0-1-prerequisites` وقت البداية |
| المتطلبات | الموجتان 0 و1 مكتملتان عند `dce22ea`، وكل commits فرعهما موجودة هنا. الاستضافة والـ staging مؤجلان بقرارك إلى ما قبل أول عميل |
| آخر commit يغيّر ‎`app/`‎ | `7b4f909` |
| الحالة | مرفوع على GitHub، **غير مدمج، وبلا PR** |
| الـ checkout الأصلي | على `worktree-billing-google-auth` عند `cbb5430`، ولم يُمس. وكذلك worktree المرحلة 0 عند `47ccb99` |

---

## 1. النتيجة

### 1.1 شكل ‎`app/`‎

| المكان | ملفات قبل | ملفات بعد |
|---|---|---|
| ‎`app/modules/`‎: الـ 20 module | — | 454 |
| ‎`app/shared/`‎ | — | 75 |
| ‎`app/workflows/`‎: 5 workflows | — | 29 |
| ‎`app/operations/`‎ و‎`app/bootstrap/`‎ | — | 7 |
| ‎`app/workers/`‎ | 26 | 6 |
| ‎`app/api/`‎ | 43 | 5 |
| ‎`app/db/`‎ | 50 | 2 |
| ‎`app/platform/`‎ | 16 | 2 |
| ‎`app/core/`‎ و‎`app/services/`‎ | 162 | حُذفتا |
| `agents` و`channels` و`integrations` و`repositories` و`schemas` | 127 | حُذفت |
| ملفات الجذر | 3 | 3 |
| **المجموع** | **427** | **583** |

الزيادة 156 ملفًا: 58 ملفًا مقصوصًا من ملفات موجودة، و99 ملف ‎`__init__`‎ للمجلدات الجديدة، ناقص `api/dependencies.py` الذي فرغ وحُذف. لا منطق جديد فيها.

### 1.2 مقارنة بشجرة [القسم 13](11-target-architecture-validation.md#13-الشجرة-النهائية)

قورنت آليًا، ملفًا ملفًا:

| في الشجرة | العدد | الآن |
|---|---|---|
| ملفات تنتقل أو تبقى مكانها | 400 | **400** |
| ملفات مقصوصة (‎`*`‎) | 58 | **58** |
| الـ ports والواجهات (‎`+`‎) | 32 | 0، لأنها للمرحلتين 2 و3 |
| تقسيم methods وclasses (‎`†`‎) | 20 | 0، لأنها للمراحل 2 إلى 4 |

وفي الكود 6 ملفات أخرى ليست في الشجرة، وكلها متوقعة:

- `checkout_service` و`campaign_service` و`follow_up_service`: انتقلت كاملة إلى modules أصحابها، والشجرة تعرضها بعد تقسيمها في مرحلة لاحقة.
- `api/platform_guard` و`agents/services/owed_turns` و`shared/resilience/circuit`: أضافتها الموجتان 0 و1 بعد كتابة الشجرة، وأماكنها من خريطة الملكية.

### 1.3 المخالفات المعمارية

**876 قبل النقل و876 بعده، قاعدة قاعدة.** تغيّرت عناوينها فقط، والاختبار يفشل لو زادت أو نقصت.

الاستخدامات المعكوسة الباقية في **36 زوجًا**، وتصير 31 بعد نقل الـ 26 method، وهما الرقمان المكتوبان في [القسم 7.3](11-target-architecture-validation.md#73-الاعتماديات-المعكوسة-الباقية). عدد المواضع هناك (182) غير قابل للإعادة لأن طريقة عدّه غير مكتوبة، فالمقارنة هنا بالأزواج.

---

## 2. الخطوات

كل خطوة commit مستقل، بالترتيب المكتوب في الخطة. المجموع في الجدول: **401 ملفًا انتقل، و262 رمزًا خرج من ملفه.**

| # | الخطوة | commit | انتقل | قُصّ | تغيّر | اختبارات مركّزة | GitHub |
|---|---|---|---|---|---|---|---|
| 1.1 | `shared/config` | `c412482` | 2 | 0 | 315 | المجموعة كاملة | [CI](https://github.com/mohamedshhahat1/wasla/actions/runs/52862946502) · [أمان](https://github.com/mohamedshhahat1/wasla/actions/runs/52862946501) |
| 1.2 | `shared/exceptions` | `7baf1d3` | 1 | 0 | 282 | المجموعة كاملة | [CI](https://github.com/mohamedshhahat1/wasla/actions/runs/52932655361) · [أمان](https://github.com/mohamedshhahat1/wasla/actions/runs/52932655483) |
| 1.3 | `shared/database` | `5549c39` | 8 | 3 | 258 | المجموعة كاملة | [CI](https://github.com/mohamedshhahat1/wasla/actions/runs/52941917234) · [أمان](https://github.com/mohamedshhahat1/wasla/actions/runs/52941917162) |
| 1.4 | `shared/observability` | `8ee01e8` | 4 | 0 | 213 | المجموعة كاملة | [CI](https://github.com/mohamedshhahat1/wasla/actions/runs/52949205381) · [أمان](https://github.com/mohamedshhahat1/wasla/actions/runs/52949205382) |
| 1.5 | `shared/channel` | `0d5f4ee` | 0 | 2 | 145 | 145 | [CI](https://github.com/mohamedshhahat1/wasla/actions/runs/52962845680) · [أمان](https://github.com/mohamedshhahat1/wasla/actions/runs/52962845585) |
| 1.6 | `shared/security` | `5221d57` | 5 | 0 | 116 | 145 | [CI](https://github.com/mohamedshhahat1/wasla/actions/runs/52962845680) · [أمان](https://github.com/mohamedshhahat1/wasla/actions/runs/52962845585) |
| 1.7 | `shared/http` | `723082d` | 12 | 7 | 144 | 145 | [CI](https://github.com/mohamedshhahat1/wasla/actions/runs/52962845680) · [أمان](https://github.com/mohamedshhahat1/wasla/actions/runs/52962845585) |
| 1.8 | باقي `shared` و`bootstrap` | `b3e2cf0` | 24 | 11 | 328 | 182 | [CI](https://github.com/mohamedshhahat1/wasla/actions/runs/52962845680) · [أمان](https://github.com/mohamedshhahat1/wasla/actions/runs/52962845585) |
| 2 | `analytics` و`audit` و`usage` | `6f9be09` | 12 | 11 | 223 | 37 | [CI](https://github.com/mohamedshhahat1/wasla/actions/runs/52965070378) · [أمان](https://github.com/mohamedshhahat1/wasla/actions/runs/52965070335) |
| 3 | `notifications` | `82fa6a3` | 13 | 0 | 62 | 66 | [CI](https://github.com/mohamedshhahat1/wasla/actions/runs/52968836254) · [أمان](https://github.com/mohamedshhahat1/wasla/actions/runs/52968836199) |
| 4 | `identity` | `56de016` | 28 | 18 | 209 | 48 | [CI](https://github.com/mohamedshhahat1/wasla/actions/runs/52971389447) · [أمان](https://github.com/mohamedshhahat1/wasla/actions/runs/52971389444) |
| 5 | `workspaces` | `32c70a1` | 21 | 23 | 327 | 28 | [CI](https://github.com/mohamedshhahat1/wasla/actions/runs/52973558390) · [أمان](https://github.com/mohamedshhahat1/wasla/actions/runs/52973558383) |
| 6 | `rag` و`knowledge` | `1a0623b` | 25 | 10 | 128 | 30 | [CI](https://github.com/mohamedshhahat1/wasla/actions/runs/52975902136) · [أمان](https://github.com/mohamedshhahat1/wasla/actions/runs/52975902183) |
| 7 | `billing` | `f33a421` | 59 | 25 | 258 | 38 | [CI](https://github.com/mohamedshhahat1/wasla/actions/runs/52978092955) · [أمان](https://github.com/mohamedshhahat1/wasla/actions/runs/52978093058) |
| 8 | `channels` | `616d99e` | 54 | 39 | 339 | 33 | [CI](https://github.com/mohamedshhahat1/wasla/actions/runs/52980529613) · [أمان](https://github.com/mohamedshhahat1/wasla/actions/runs/52980529634) |
| 9 | `media` | `9aec2e1` | 17 | 6 | 123 | 9 | [CI](https://github.com/mohamedshhahat1/wasla/actions/runs/52983069715) · [أمان](https://github.com/mohamedshhahat1/wasla/actions/runs/52983069894) |
| 10 | `contacts` | `abec58f` | 8 | 22 | 142 | 48 | [CI](https://github.com/mohamedshhahat1/wasla/actions/runs/52985271819) · [أمان](https://github.com/mohamedshhahat1/wasla/actions/runs/52985271775) |
| 11 | `conversations` | `1b4f985` | 9 | 25 | 219 | 33 | [CI](https://github.com/mohamedshhahat1/wasla/actions/runs/52987604819) · [أمان](https://github.com/mohamedshhahat1/wasla/actions/runs/52987604793) |
| 12 | `agents` و`agent_turn` | `9687ed7` | 25 | 25 | 176 | 27 | [CI](https://github.com/mohamedshhahat1/wasla/actions/runs/52990094439) · [أمان](https://github.com/mohamedshhahat1/wasla/actions/runs/52990094475) |
| 13 | `leads` | `076c4ad` | 5 | 2 | 78 | 56 | [CI](https://github.com/mohamedshhahat1/wasla/actions/runs/52994948573) · [أمان](https://github.com/mohamedshhahat1/wasla/actions/runs/52994948596) |
| 14 | `follow_ups` | `25bd3a8` | 11 | 11 | 83 | 19 | [CI](https://github.com/mohamedshhahat1/wasla/actions/runs/52997262998) · [أمان](https://github.com/mohamedshhahat1/wasla/actions/runs/52997262061) |
| 15 | `campaigns` | `7ffb6f8` | 25 | 14 | 118 | 25 | [CI](https://github.com/mohamedshhahat1/wasla/actions/runs/52999515138) · [أمان](https://github.com/mohamedshhahat1/wasla/actions/runs/52999515077) |
| 16 | الـ workflows الأربعة الباقية | `fb60540` | 14 | 4 | 107 | 20 | [CI](https://github.com/mohamedshhahat1/wasla/actions/runs/53001598485) · [أمان](https://github.com/mohamedshhahat1/wasla/actions/runs/53001598508) |
| 17 | `realtime` و`reporting` و`platform` و`operations` و`workers` | `4e16880` | 19 | 4 | 73 | 43 | [CI](https://github.com/mohamedshhahat1/wasla/actions/runs/53003550362) · [أمان](https://github.com/mohamedshhahat1/wasla/actions/runs/53003550302) |

- **«تغيّر»** كل ملف في الـ commit، وأغلبه تعديل استيراد.
- الخطوات 1.5 إلى 1.8 رُفعت معًا وفُحصت مرة واحدة على GitHub. وكل خطوة بعدها رُفعت وحدها بعد نجاح ما قبلها.
- قبل 1.2 ثلاثة merges من فرع الموجتين (`0145fd6` و`ec0560a` و`228a9a5`): إصلاحات في الواجهة واختباراتها، لا علاقة لها بالنقل.
- في الخطوة 12، وفي commitي التوثيق، فشلت job واحدة على GitHub ونجحت عند إعادتها على نفس الـ commit. السبب في [القسم 4.3](#43-ثلاثة-اختبارات-فشلت-مرة-ثم-نجحت).
- بعد الخطوات ثلاثة commits بلا نقل:
  - `4f10b48` يصحّح وصفين في ملف الـ API المنشور يذكران اسم ملف قديم. تأجّل حتى يبقى الملف متطابقًا حرفيًا طوال النقل.
  - `d7819d0` يصحّح تعليقات ومستندات تسمّي ملفات بأسمائها القديمة. لا يتغير فيه كود.
  - `ab05ae2` إصلاح في إعداد الاختبارات وحده، سببه في [القسم 4.3](#43-ثلاثة-اختبارات-فشلت-مرة-ثم-نجحت).
- وأخيرًا `7b4f909` ينقل آخر ملفين من الـ 400، بعد موافقتك ([القسم 5](#5-قرارك-الملفان-الأخيران)).
- بعد إغلاق المرحلة دُمجت أربعة إصلاحات في الاختبارات وأدواتها ([القسم 4.4](#44-أعطال-قديمة-أصلحت-بعد-النقل)). لا تغيّر ‎`app/`‎ ولا الـ migrations ولا الواجهة.

---

## 3. كيف ثبت أن السلوك لم يتغير

النقل نفّذته أداة تقرأ الكود وتعيد كتابة الاستيراد، ثم قارنت ما قبل كل خطوة بما بعدها:

| ما قورن | النتيجة |
|---|---|
| كل جملة في المستوى الأعلى من كل ملف | هي نفسها. الاستثناء: قوائم ‎`__all__`‎، وقوائم الـ routers التي قُسمت، ونصوص تذكر مسارات |
| كل اسم مستورد | يصل إلى نفس الكائن |
| ملف الـ OpenAPI | متطابق حرفيًا في كل commit نقل |
| الـ 272 operation | نفس الدالة التي ترد، ونفس شروط الدخول وحدود المعدّل عليها |
| الـ 432 schema | متطابقة |
| الـ 70 جدولًا | نفس الـ SQL، بترتيب الأعمدة والقيود والـ enums والـ triggers |
| أحداث القاعدة، والمقاييس، والـ middleware، و13 نوع worker، و180 إعدادًا | متطابقة |
| ملفات الـ migrations الـ 143 | لم يتغير فيها إلا سطرا استيراد في `0069` ([القسم 5](#5-قرارك-الملفان-الأخيران)). ومثلهما في ‎`alembic/env.py`‎ |
| دورات الاستيراد | لا شيء: كل ملف من الـ 583 استُورد أولًا في عملية جديدة ونجح |
| وقت تحميل الـ API والـ worker | لم يتغير: نحو 2.8 و1.7 ثانية |

أسماء الـ queues ومحتوى الـ jobs لا تحمل مسار أي ملف، فالرسائل القديمة تُقرأ بعد النقل كما هي.

**ما تغيّر فعلًا، وهو متوقع:**

1. حقل `logger` في الـ logs يحمل الاسم الجديد للملف. لا تنبيه في المستودع يعتمد عليه.
2. ترتيب بعض العناوين في صفحة ‎`/docs`‎ التفاعلية، لأن 5 ملفات routes قُسمت كما في الخطة.
3. الـ worker لم يعد يحمّل 10 classes لا يستعملها، أغلبها للتقارير، لأنها خرجت من ملفات يستعملها.

---

## 4. الاختبارات

### 4.1 بعد كل خطوة

لم تبدأ خطوة قبل نجاح كل فحوص التي قبلها:

- Ruff وBlack و‎`mypy app tests`‎.
- كل الـ unit tests (4,243)، ومعها 161 اختبارًا للقواعد المعمارية وتسجيل الجداول وعقد الـ API.
- الاختبارات المركّزة لكل خطوة من [القسم 16.2](11-target-architecture-validation.md#162-خطوات-المرحلة-1).
- upgrade ثم downgrade ثم upgrade، و`alembic check`، و`test_schema_parity.py`.
- بناء الـ image، وتشغيل الـ API والـ worker منها وإيقافهما.
- البحث عن المسارات القديمة في الكود والسكربتات والتوثيق والـ workflows.

وعلى GitHub: 18 job للـ CI و4 للأمان.

### 4.2 على الشكل النهائي

على ملفات `ab05ae2`، على Linux، بالإصدارات المثبتة في الـ lock، وبقواعد وRedis خاصة بهذا العمل:

| المجموعة | النتيجة |
|---|---|
| كل الاختبارات على قاعدة من الـ models | **8,831 نجحت كلها**. 17 متخطى |
| integration وe2e على قاعدة من الـ migrations | **4,430 نجحت كلها**. 2 متخطى |
| فحص البيانات المتبقية بعد الاختبارات | 379 نجحت كلها |
| `test_two_hundred_streams_on_one_process` وحده | نجح |
| رحلات كاملة على API وworker حقيقيين مع مزوّدين وهميين (`tests/e2e_stack/smoke.py`)، على `4f10b48` | نفس نتيجة `1534e19` رحلةً رحلة: 10 نجحت، وJ6 سجّلت النتيجة التي يتوقعها السكربت |

بعد هذا التشغيل تغيّر كود التطبيق مرة واحدة: نقل آخر ملفين في `7b4f909`. أُعيدت له فحوص [القسم 4.1](#41-بعد-كل-خطوة) كلها، ومعها 434 اختبارًا لكل ما يلمس الملفين، ثم كل الـ CI على GitHub.

المتخطى كله يحتاج شيئًا لا يُشغَّل هنا عمدًا: مفتاح OpenAI حقيقي، أو إصدارًا قديمًا من pgvector، أو قاعدة من الـ migrations لاختبار مكانه المجموعة الثانية.

**الأوامر:**

</div>

```bash
ruff check . && black --check . && mypy app tests
pytest tests/unit/test_architecture_rules.py tests/unit/test_architecture_detection.py tests/unit/test_model_registration.py tests/unit/test_openapi_export.py
python -m tests.architecture.baseline
python -m scripts.export_openapi --check
python -m scripts.ci_shards files --suite model --shards 12 --index N        # then pytest on them
python -m scripts.ci_shards files --suite migrations --shards 10 --index N   # with WASLA_TEST_SCHEMA=migrations
alembic upgrade head && alembic downgrade base && alembic upgrade head
python -m scripts.db_preflight verify && alembic check
pytest tests/integration/test_schema_parity.py -rs
docker build --target runtime -t wasla:p1 . && scripts/ci_container_smoke.sh wasla:p1
```

<div dir="rtl">

### 4.3 ثلاثة اختبارات فشلت مرة ثم نجحت

كلها حساسة للتوقيت. السبب في كل منها مُثبت على `1534e19` أيضًا، أي قبل أي نقل:

| الاختبار | أين فشل | السبب |
|---|---|---|
| `test_the_audit_amplifying_pdf_is_refused_or_killed_and_never_stalls_the_loop` | GitHub، الخطوة 12 | يرفض أي وقفة أطول من ثانية |
| `test_a_worker_held_before_its_upload_past_its_lease_uploads_once` | GitHub، commitا التوثيق | يعطي الـ worker مهلة نصف ثانية |
| `test_two_workers_make_one_collection_attempt_per_invoice` | تشغيل محلي كامل سابق | يشترط أن يلحق الـ worker الثاني ويأخذ شغلًا |

**الأول والثاني لهما أصل واحد، وأُصلح في `ab05ae2`.** تنظيف الذاكرة في Python يوقف عملية الاختبارات كلها قرابة ثانية، لأنها تحمل أكثر من مليون كائن في آخرها. الآن يحدث التنظيف بين ملفات الاختبارات، لا في وسط اختبار:

| على الـ shards الاثنين اللذين فشلا | قبل | بعد |
|---|---|---|
| أطول وقفة أثناء اختبار | 0.98 ثانية | 0.18 ثانية |
| مجموع وقت التنظيف | 113 ثانية | 49 ثانية |

لم يتغير أي اختبار ولا أي حدّ فيه. وفي الإنتاج مهلة الـ worker في الحملات 300 ثانية، فوقفة كهذه لا تؤثر فيها.

**الثالث أُصلح في `53229e9`.** كان يفشل كلما تأخر أحد الـ workers ثانية ونصفًا، على الكودين. ولم تُحصَّل فاتورة مرتين في أي مرة. الآن ينتظر كل worker عند أول فاتورة يمسكها حتى يمسك الآخر واحدة، فلم يعد الاختبار يعتمد على السرعة.

### 4.4 أعطال قديمة أُصلحت بعد النقل

وُجدت أثناء النقل ولم تُلمس وقتها، لأن خطوة النقل لا تصلح شيئًا. أُصلحت على branch مستقل ثم دُمج هنا. كلها في الاختبارات وأدواتها، لا في التطبيق. وعلى الشكل المدموج (`56ca73d`) نجحت كل jobs الـ CI (التشغيل [53030214493](https://github.com/mohamedshhahat1/wasla/actions/runs/53030214493)):

| commit | العطل | الآن |
|---|---|---|
| `53229e9` | `test_two_workers_make_one_collection_attempt_per_invoice` يفشل أحيانًا على جهاز مزدحم | لا يعتمد على السرعة ([القسم 4.3](#43-ثلاثة-اختبارات-فشلت-مرة-ثم-نجحت)) |
| `a35dfcc` | الحالة `R22` في `scripts/run_security_mutations.py` تبحث عن سطر لم يعد موجودًا، فلا تعمل | تستهدف الفحص في مكانه الحالي، واختبارها يمسكها |
| `d8c5198` | الحالتان `M3` و`B2` في `scripts/run_omnichannel_mutations.py` تجدان سطرهما أكثر من مرة، فلا تعملان | كل واحدة تجد مكانًا واحدًا، واختبارها يمسكها |
| `827e2a8` | أمرا `tests/e2e_stack/billing_states.py` يفشلان على الستاك: `saved-card` لأن مفتاحًا غير مضبوط في `docker-compose.e2e.yml`، و`refunded` لأن PostgreSQL ترفض الفاتورة التي يكتبها | الأمران يعملان، والاختبار يمسك العطلين لو رجعا |

---

## 5. قرارك: الملفان الأخيران

في أول نسخة من هذا التقرير (`b0824ac`) كان ملفان ما زالا في مكانهما القديم، والقرار PARTIAL بسببهما. السبب أن migration قديمة (‎`20260919_0069_protect_payment_tokens.py`‎) تستوردهما بالاسم، والتكليف يمنع تعديل أي migration. وهذا أحد [قراراتك المكتوبة في القسم 17.1](11-target-architecture-validation.md#171-قرارات-صاحب-المشروع).

وافقت في 2026-12-31 على تعديل سطرَي الاستيراد، فانتقل الملفان في `7b4f909`:

| | |
|---|---|
| ‎`app/core/crypto.py`‎ | صار ‎`app/shared/security/crypto.py`‎ |
| ‎`app/services/payment_token_service.py`‎ | صار ‎`app/modules/billing/services/payment_token_service.py`‎ |
| الـ migration | تغيّر السطران 18 و19 فقط. الـ SQL ورقم النسخة وترتيبها كما هي |
| القواعد الموجودة | لا تتأثر، لأن هذه الـ migration طُبّقت عليها من قبل ولا تعمل مرة ثانية |
| ‎`app/core/`‎ و‎`app/services/`‎ | لم يبق فيهما شيء، فحُذفتا |

**ما فُحص قبل الرفع:** كل فحوص [القسم 4.1](#41-بعد-كل-خطوة)، و434 اختبارًا لكل ما يلمس الملفين. منها تشفير رموز البطاقات، وتطبيق هذه الـ migration نفسها على بطاقة محفوظة من قبلها. وقورن التطبيق بعد تحميله بما كان عليه قبل هذا الـ commit في 12 عملية، فلم يظهر فرق.

---

## 6. ما بقي مفتوحًا

**حدود التحقق:**

- **الواجهة لم تُختبر على هذا الـ branch بعد النقل.** أُلغي تشغيل الـ Frontend workflow بطلبك. النقل غيّر فيها 5 أسطر فقط: 4 تعليقات، ومسار ملف يقرؤه اختبار واحد (فُحص محليًا). والعقد متطابق عدا نصّ الوصفين المذكورين في [القسم 2](#2-الخطوات)، ورحلات الـ API نجحت محليًا. شغّل الـ workflow مرة قبل الدمج.
- **لا staging ولا مزوّد حقيقي.** شروط [القسم 17.3](11-target-architecture-validation.md#173-شروط-قبل-أول-إصدار-بعد-النقل) قبل أول إصدار ما زالت كلها مطلوبة، وهي مؤجلة بقرارك إلى ما قبل أول عميل.
- لو كان عندك تنبيه خارج المستودع يعتمد على حقل `logger`، راجعه.
- **القسم 5 من `claude.md` ما زال يصف المجلدات القديمة** مثل ‎`app/services/`‎. هو ملف تعليماتك فلم ألمسه، لكن كل جلسة جديدة تقرؤه.

**الدمج:**

- في `worktree-billing-google-auth`: مباشر بلا تعارض، لأن كل commits الفرع موجودة هنا.
- في `fe-tend-design-20261231` (التصميم الجديد): 8 ملفات متعارضة، **كلها من إصلاحات الموجتين وليست من النقل**. هي نفسها الثمانية بالضبط لو دُمج فرع الموجتين وحده.
- فرع قديم فيه كود backend: يُطبَّق عليه النقل قبل الدمج، وليس بعده.

**التراجع:** `git revert` لآخر commit، ثم الذي قبله، وهكذا. كل commit يعمل وحده. و`56ca73d` دمج فقط، فيُتخطّى.

---

## 7. حالة الإكمال

| # | المعيار | الحالة |
|---|---|---|
| 1 | الخطوات الـ 17 بترتيبها، كل واحدة في commit مستقل | PASS |
| 2 | كل ملف في مكانه في القسم 13 | PASS، 400 من 400 |
| 3 | الـ 272 operation والـ 432 schema | PASS |
| 4 | قاعدة البيانات والـ 70 جدولًا والـ migrations | PASS، مع سطرَي الاستيراد [بموافقتك](#5-قرارك-الملفان-الأخيران) |
| 5 | الـ queues وأنواع الـ workers ونقاط التشغيل | PASS |
| 6 | اختبارات المرحلة 0 فعّالة، والمخالفات 876 كما هي | PASS |
| 7 | لا شيء من المرحلة 2 | PASS |
| 8 | الاختبارات المحلية الكاملة | PASS |
| 9 | jobs الـ CI والأمان خضراء | PASS، التشغيل [53022562227](https://github.com/mohamedshhahat1/wasla/actions/runs/53022562227) |
| 10 | الـ checkout الأصلي وworktree المرحلة 0 لم يُمسا | PASS |

**القرار: PASS.** كل ملف في مكانه المكتوب في الخطة، والـ API وقاعدة البيانات كما كانا. المرحلة 2 لم تبدأ، وتحتاج موافقة مستقلة.

</div>
