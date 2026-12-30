<div dir="rtl">

# 07 — تقييم الاعتمادية

يجيب هذا المستند عن سؤالين: **ماذا يحدث عندما يفشل شيء؟** و**هل يعود النظام وحده إلى الحالة الصحيحة؟**
السعة والأداء في [04-system-design-analysis.md](04-system-design-analysis.md)، والمشكلات بمعرفاتها في [08-technical-debt.md](08-technical-debt.md#4-سجل-المشكلات).

---

## 1. الخلاصة

- **منع الإرسال المزدوج ممتاز.** النظام يفضّل ألا يرسل على أن يرسل مرتين، وهذا مطبق في كل المسارات.
- **الثمن غير مغطى بالكامل:** عندما لا يُعاد العمل، يجب أن يعرف أحد. هذا ناقص في حالتين تخصان أهم وظيفة في المنتج، وهي الرد على العميل:
  - **ARCH-02:** الـ job اختفى من Redis.
  - **ARCH-03:** مزود الـ AI تعطل بعد بدء الـ turn.
- البنية التحتية بلا أي تكرار حقيقي، لأن كل شيء على host واحد (ARCH-06).

---

## 2. الـ reliability patterns

| الـ pattern | الحالة | أين | هل هو صحيح؟ | حالات غير مغطاة | هل اختُبر الاسترداد؟ |
|---|---|---|---|---|---|
| Circuit Breaker | غير موجود | — | — | مزود بطيء يُستدعى في كل turn حتى انتهاء المهلة (ARCH-15) | — |
| Retry | منفذ | `app/workers/retry.py:93`، وفي clients المزودين | نعم، لفئات محددة فقط، وتُحترم `Retry-After` حتى 30 ثانية | — | نعم |
| Exponential Backoff | منفذ | `app/workers/retry.py:247`، والبريد من 30 ثانية حتى ساعة. client الخاص بـ OpenAI يستخدم linear backoff مع jitter (`app/integrations/openai/client.py:391`) | نعم | — | نعم |
| Bulkhead | جزئي | `app/services/extraction.py:96`، و3 embeddings متوازية (`app/core/config.py:572`) | نعم في نطاقه | كل أنواع الـ workers في event loop واحد وpool واحد (ARCH-13) | لا |
| Timeout | منفذ | القاعدة 30 ثانية، والـ lock خمس ثوانٍ، وRedis، وHTTP، والطلب كاملًا 60 ثانية (`app/core/config.py:837`) | نعم | — | جزئيًا |
| Rate Limiting | جزئي | `app/core/rate_limit.py`، بـ fallback محلي للحدود الأمنية | نعم | ‎`/platform/*`‎ بلا حدود (ARCH-08)، والميزانية مشتركة لكل الفريق (ARCH-21) | نعم |
| Load Balancing | جزئي | nginx على نسختين | نعم | كلتاهما على نفس الـ host | لا |
| Health Check | منفذ | `app/api/health.py`، وheartbeat لكل loop في الـ worker | نعم، ولا تعتمد liveness على القاعدة | الـ heartbeat يثبت أن الـ loop يعمل، لا أنه يتقدم. موثق داخل ملف Compose | جزئيًا |
| Failover | غير موجود | — | — | ARCH-06 | لا |
| Backpressure | جزئي | SSE queue بحد 1,000 مع resync (`app/services/realtime.py:113`) | نعم في نطاقه | لا حد لطول الـ pending queue | لا |
| Idempotency | منفذ | event log، ومفاتيح الإرسال، وunique constraints | نعم | لا فجوة معروفة | نعم، وبكثافة |
| Transactional Outbox | جزئي | البريد فقط (`app/repositories/email_repository.py:99`) | نعم | الـ agent jobs (ARCH-02) | نعم للبريد |
| Dead Letter Queue | منفذ | `app/workers/queue.py:124`، مع أمر replay للمشغّل | نعم | الحد 1,000، والأقدم يُحذف | نعم |
| Graceful Degradation | جزئي | فشل البحث في المعرفة لا يمنع الرد، والرد الفارغ يتحول إلى رسالة وhandoff | نعم في هذه الحالات | تعطل المزود نفسه (ARCH-03) | نعم للحالات المنفذة |
| Fault Isolation | جزئي | savepoint لكل event، وخطأ في أداة لا يهدم الـ turn | نعم | عملية worker واحدة تجمع كل الأنواع | نعم |
| Disaster Recovery | جزئي | drills موثقة في `docs/BACKUP.md` | نعم كآلية | بيانات صناعية فقط، وWAL غير مفعّل | drill، لا إنتاج |
| Backup and Restore | منفذ | سكربتات وsystemd timer وتنبيه تأخر | نعم | Redis والوسائط خارجها | drill |
| Distributed Tracing | جزئي | OpenTelemetry عبر الـ API والـ queue | نعم | مغلق افتراضيًا (ARCH-17) | — |
| Structured Logging | منفذ | `app/core/logging.py` | نعم | الـ redaction بأسماء الحقول فقط (ARCH-31) | نعم |

---

## 3. ماذا يحدث عند تعطل كل مكوّن؟

| المكوّن | الأثر | هل يتعافى وحده؟ | هل ينتشر العطل؟ |
|---|---|---|---|
| **PostgreSQL** | كل شيء يتوقف بـ 503. الـ webhooks تفشل، وMeta تعيد الإرسال | نعم عند العودة | نعم، هو نقطة فشل مفردة |
| **Redis قصيرًا** | الرسائل تُحفظ ويرد الـ webhook بـ 200، والدخول يعمل، والتجديد يرفض بـ 503. بعد العودة يعيد `inbound_recovery` ما لم يُسلَّم خلال دقائق | نعم للرسائل التي لم تُسلَّم للـ queue | محدود |
| **Redis مع فقد بيانات** | jobs الوسائط والفهرسة تُستعاد من القاعدة. **الـ agent jobs المقبولة تضيع** (ARCH-02) | لا للـ agent jobs | — |
| **امتلاء Redis pool** | تفشل عمليات Redis في عملية الـ API كلها (ARCH-01) | نعم عندما تُغلق inboxes | نعم داخل العملية |
| **OpenAI** | ثلاث محاولات، ثم يتوقف الـ turn بلا رد وبلا handoff (ARCH-03) | لا | لا، لكن الـ workers تنشغل بالانتظار |
| **Embeddings** | الفهرسة تُعاد لاحقًا، والرد يستمر بلا معرفة | نعم | لا |
| **Meta API** | الحملات تتوقف مؤقتًا وتعود، والنتيجة غير المؤكدة لا تُعاد ويصدر عنها تنبيه | جزئيًا، وبقصد | لا |
| **Paymob** | الـ checkout يفشل بوضوح، والـ reconciliation يكمل ما بدأ | نعم | لا |
| **Resend** | الـ outbox يعيد المحاولة حتى ساعة بين المحاولات | نعم | لا |
| **Object storage** | الوسائط تفشل وتُعاد، وبقية النظام يعمل | نعم | لا |
| **الـ host كله** | توقف كامل. الاستعادة يدوية من آخر نسخة | لا | نعم |
| **worker واحد** | الـ jobs تعود بعد انتهاء الـ lease، والـ turn الذي بدأ لا يُعاد | نعم، ما عدا الـ turn الذي بدأ | لا |

---

## 4. أهم المشكلات بالتفصيل

### 4.1 ARCH-01 — SSE يستنزف Redis pool المشترك

**السبب**

1. لكل عملية API حوض اتصالات واحد بحد 20 (`app/core/redis.py:40` و`app/core/config.py:476`).
2. الـ `StreamHub` يفتح قارئًا لكل **workspace** له inbox مفتوح، والقارئ يحجز اتصالًا لمدة 5 ثوانٍ متكررة (`app/services/realtime.py:64` و`app/services/realtime.py:188`).
3. الـ hub يستخدم نفس الـ client المشترك (`app/api/v1/events.py:45`).

**التجربة:** عند 18 و19 workspace بقي كل شيء يعمل. عند 20 و25 فشل `PING` برسالة `Too many connections`، وفشل `RefreshTokenStore.spend` بـ 503. استُخدم Redis بديل محلي، وليس Redis حقيقيًا ولا load test.

**الأثر المتوقع من الكود:** يفشل refresh وlogout وSSE tickets وGoogle login على تلك النسخة، وتفشل إضافة jobs الردود فتنتظر 5 دقائق على الأقل حتى دورة الاسترداد. مع نسختين من الـ API يصبح المدى بين 20 و40 workspace مفتوحًا في نفس اللحظة تقريبًا، وهو رقم صغير لمنصة SaaS.

**لماذا لم يُكتشف؟** اختبار السعة يفتح 200 stream لـ workspace **واحد** (`tests/integration/test_events_capacity.py`)، والتنبيه يعد الـ streams لا الـ workspaces، ووثيقة النشر تصف القارئ لكل workspace دون ربطه بحد الاتصالات (`docs/DEPLOYMENT.md:191`).

**الاتجاه المقترح:** pool منفصل للقراء، والأفضل قارئ واحد لكل عملية يقرأ كل الـ streams معًا. رفع الحد حل مؤقت.

### 4.2 ARCH-02 — agent job مفقود لا يُستعاد ولا يظهر

**السبب**

- عند قبول الـ job في Redis يصبح الـ event `PROCESSED`، ودورة الاسترداد تعمل على `RECEIVED` فقط.
- لا يوجد استعلام يبحث عن "رسالة واردة بلا turn وبلا رد".

**كيف يضيع الـ job؟**

1. توقف مفاجئ للـ host خلال آخر ثانية تقريبًا (`appendfsync everysec`).
2. فقد volume الخاص بـ Redis، أو استعادة النظام من نسخة احتياطية.
3. نافذة صغيرة في `promote_due`: حذف من مجموعة ثم إضافة إلى أخرى في أمرين منفصلين (`app/workers/queue.py:666` و`app/workers/queue.py:667`). التجربة أظهرت أن قطع الاتصال بينهما يترك الـ job في لا مكان.

**تناقض في الوثائق:** `ARCHITECTURE.md:643` يقول إن الـ queues الثلاث قابلة لإعادة البناء، و`docs/BACKUP.md:42` يقول إن الرد يتأخر ولا يضيع، بينما `docs/RUNBOOK.md:1112` يقول إن لا شيء يعيدها. الكود يؤيد الـ runbook.

**الاتجاه المقترح:** دورة استرداد للرسائل الحديثة التي لا يوجد لها turn، بحد عمر معقول حتى لا يصل رد قديم، مع handoff لما تجاوز الحد، ومعها metric وتنبيه، وتحويل `promote_due` إلى Lua.

### 4.3 ARCH-03 — تعطل مزود الـ AI يترك العميل بلا رد

**السبب:** بعد ‎`progress.engage()`‎ (`app/workers/ai_worker.py:765`) لا تُعاد المحاولة أبدًا (`app/workers/ai_worker.py:372`). إذا فشل النداء بعد محاولاته الثلاث، يُعاد الـ allowance ويذهب الـ job إلى الـ dead letter. لا يوجد handoff ولا رسالة للعميل، والمحادثة تبقى في وضع AI. اختبار المشروع نفسه يثبت أن `charge_state` الخاص بالـ turn يصبح `RELEASED` بسبب `GENERATION_FAILED` (`tests/integration/test_ai_turn_charging.py:379`)، أما الـ turn فيبقى في حالة `engaged` بلا نهاية كما يشرح الـ runbook.

**ما الموجود اليوم؟** تنبيهان لفريق المنصة: `OpenAIUnavailable` بدرجة critical (`deploy/monitoring/alerts.yml:818`)، و`AgentTurnsStranded` بدرجة warning (`deploy/monitoring/alerts.yml:837`). والـ runbook يطلب استخراج المحادثات بـ SQL والرد يدويًا (`docs/RUNBOOK.md:567`). الشركة صاحبة العميل لا تعلم إلا إذا لاحظت رسالة غير مقروءة.

**لماذا هو قابل للحل بأمان؟** عدم الإعادة صحيح لأن الرد قد يكون وصل. لكن عندما يكون `charge_state` هو `RELEASED` **فالنظام يعرف يقينًا أن الرد لم يُرسل**، لأن الفشل حدث قبل خطوة الإرسال. المشروع لديه بالفعل السلوك المناسب للرد الفارغ: رسالة قصيرة للعميل ثم handoff (`app/workers/ai_worker.py:1001`). المطلوب استخدامه هنا أيضًا.

### 4.4 ARCH-06 — نقاط الفشل المفردة

| المكوّن | النسخ | أثر الفقد |
|---|---|---|
| الـ host | 1 | كل شيء |
| PostgreSQL | 1 | كل شيء |
| Redis | 1 | queues والجلسات والـ realtime |
| nginx | 1 | كل الدخول |

الهدف المكتوب RPO 5 دقائق وRTO ساعتان. الواقع الحالي هو `pg_dump` يومي، أي فقد حتى نحو 24 ساعة (`docs/BACKUP.md:601`). لا يوجد `maxmemory` لـ Redis، ونموه غير المحدود يهدد الـ host نفسه.

### 4.5 ARCH-14 — انقطاع مع كل إصدار

`up -d --wait` يعيد إنشاء النسختين معًا، ولا يوجد rolling update. بعض الإصدارات أيضًا لا يعمل معها الكود القديم على الـ schema الجديد، والـ runbook يطلب إيقاف الـ API والـ workers يدويًا قبل الـ migration، ولا يفعل الـ workflow ذلك.

---

## 5. سلامة الـ jobs

| السؤال | الإجابة |
|---|---|
| job مكرر | آمن: claim في القاعدة |
| worker يموت قبل البدء | يعود الـ job بعد انتهاء الـ lease (120 ثانية افتراضيًا) |
| worker يموت بعد البدء | الـ agent job يدخل quarantine ولا يُعاد، وبقية الأنواع تُعاد |
| إيقاف منظم | كل loop يكمل ما في يده، والمهلة 60 ثانية للـ worker |
| job سام | dead letter بعد محاولات محددة |
| ازدحام | FIFO واحدة، ولا توجد عدالة بين الشركات (ARCH-13) |
| lease أثناء عمل طويل | يُجدَّد، ويوجد سباق نظري مع تثبيت المرحلة (ARCH-27) |

---

## 6. الاختبارات الموجودة للفشل

المشروع يختبر الفشل بجدية، وهذا أصل مهم. من أمثلة الملفات في ‎`tests/integration/`‎:

`test_whatsapp_inbound_recovery.py`، `test_ingestion_recovery.py`، `test_media_crash_recovery.py`، `test_media_attempt_recovery.py`، `test_billing_crash_recovery.py`، `test_dead_letter_atomicity.py`، `test_session_dependency_outage.py`، `test_tool_failure_containment.py`، `test_provider_error_sweeps.py`، `test_opt_out_recovery.py`، `test_migration_recovery.py`، `test_entitlement_races.py`، `test_crm_races.py`.

**ما لا يوجد له اختبار:**

- streams من عدة workspaces على Redis pool واحد.
- agent job قُبل ثم اختفى.
- handoff بعد فشل المزود (لأن السلوك نفسه غير موجود).
- hints مع savepoints متداخلة.
- النظام كاملًا تحت حمل أو أثناء نشر.

---

## 7. الأولويات

| الترتيب | العمل | لماذا أولًا |
|---|---|---|
| 1 | ARCH-03: رسالة قصيرة وhandoff عند فشل المزود | أكبر أثر على العميل وأقل تعديل |
| 2 | ARCH-01: فصل قراءات SSE | يظهر مع عدد شركات صغير |
| 3 | ARCH-02: استرداد أو تصعيد للرسائل بلا turn | يغلق آخر ثغرة صامتة |
| 4 | ARCH-06: WAL archiving أو قاعدة مُدارة | يحول هدف الـ RPO إلى واقع |
| 5 | ARCH-15: circuit breaker لـ OpenAI وMeta | يحرر الـ workers أثناء العطل |
| 6 | ARCH-14: نشر دون انقطاع | بعد أول نشر ناجح |

</div>
