<div dir="rtl">

# 06 — تقييم الأمن

يقيّم هذا المستند **بنية الأمن** وليس الثغرات الفردية فقط: الهوية، الصلاحيات، عزل الـ tenants، الأسرار، التكاملات، والبنية التحتية.
لا يحتوي هذا المستند على أي قيمة سرية. المشكلات بمعرفاتها في [08-technical-debt.md](08-technical-debt.md#4-سجل-المشكلات).

> هذا تقييم بقراءة الكود والإعدادات مع حصر آلي للـ routes. **لم يُجرَ penetration test.**

---

## 1. الخلاصة

- الأمن داخل التطبيق **قوي ومقصود**: الهوية مفصولة عن الشركات، والعضوية تُقرأ في كل request، والـ webhooks موقعة، والأسرار المخزنة مشفرة، والقراءات الإدارية مسجلة.
- **لم يُعثر على تسريب بيانات بين الـ tenants.**
- الفجوات المهمة في ثلاث مناطق: **حسابات طاقم المنصة**، و**عدم وجود طبقة عزل ثانية في القاعدة**، و**أمن التشغيل** (ثغرة معروفة، وTLS، وحماية `main`).

---

## 2. مصفوفة التقييم

| المجال | الحالة | أهم دليل | الفجوة |
|---|---|---|---|
| Authentication | جيد | argon2 (`app/core/security.py:40`)، وتحقق ثابت الزمن | لا MFA |
| Session management | قوي | rotation مع كشف إعادة الاستخدام (`app/services/auth_service.py:606`) | لا kid للمفتاح |
| Authorization (RBAC) | قوي | `app/api/dependencies.py:1009` و`app/api/dependencies.py:1062` | — |
| Tenant isolation | جيد | `app/repositories/base.py:60` | طبقة واحدة (ARCH-09) |
| حسابات المنصة | ضعيف نسبيًا | مُنح بأمر تشغيلي ومسجل | لا MFA ولا rate limit ولا إعادة تأكيد (ARCH-08) |
| OAuth | قوي | state وnonce وPKCE وربط بالمتصفح (`app/core/oauth_flow.py:134`) | — |
| Webhooks | قوي | توقيع إجباري لكل مزود | — |
| Secrets المخزنة | قوي | AES-256-GCM مع key ring (`app/core/crypto.py:150`) | إعادة التشفير يدوية (ARCH-18) |
| Secrets التشغيل | مقبول | مقسمة لكل عملية | environment variables (ARCH-19) |
| Rate limiting | جيد للشركات | 184 route محدودة | لا شيء على ‎`/platform/*`‎ |
| SSRF | قوي | `app/core/net.py:211` | — |
| CSRF وCORS وheaders | قوي | tokens في الذاكرة، وCSP بـ nonce | — |
| Audit logging | قوي | append-only على مستوى القاعدة | — |
| Dependency security | يحتاج عملًا | lock بـ hashes | ثغرة HIGH مفتوحة (ARCH-07) |
| Infrastructure | يحتاج عملًا | non-root وcap_drop | شبكة واحدة، وTLS غير مفعّل (ARCH-05 وARCH-19) |
| Repository وCI | يحتاج عملًا | actions مثبتة بـ SHA | عام وغير محمي (ARCH-16) |

---

## 3. عزل الـ tenants

### 3.1 كيف يعمل الآن

1. الـ workspace يأتي من الـ token فقط، وليس من أي قيمة يرسلها العميل.
2. العضوية والشركة تُقرآن من القاعدة في كل request (`app/api/dependencies.py:332`).
3. `TenantScopedRepository` يفرض الـ filter على كل قراءة، والمورد الموجود في شركة أخرى يعطي 404 مثل غير الموجود تمامًا.
4. 58 foreign key مركبة تمنع القاعدة من ربط صف بشركة أخرى.
5. اختبارات عزل صريحة: `tests/integration/test_tenant_isolation.py` و`tests/integration/test_tenant_relational_integrity.py` واختبارات خاصة بالمعرفة والوسائط والـ AI context.

### 3.2 المراجع التي لا تتحقق منها القاعدة

يوجد 20 foreign key بعمود واحد بين جدولين كلاهما مرتبط بـ tenant. حالتها:

| الحماية | العدد | المراجع |
|---|---|---|
| Billing triggers ترفض المرجع الخاطئ | 3 | `custom_plan_offers.plan_id`، `subscriptions.plan_id`، `topup_purchases.topup_product_id` |
| Composite key إضافي كامل | 1 | `campaigns.account_id` (migration 0106) |
| Composite key يعمل فقط عند وجود الهوية | 1 | `campaign_recipients.contact_id` |
| **لا تحقق من القاعدة** | **15** | انظر القائمة |

القائمة: `agent_tools.agent_id`، `whatsapp_templates.account_id`، `campaigns.template_id`، `analytics_events.conversation_id`، `business_initiated_sends.message_id`، `business_initiated_sends.campaign_id`، `campaign_recipients.message_id`، `campaign_recipients.campaign_id`، `campaign_recipients.conversation_id`، `campaign_test_sends.message_id`، `follow_ups.message_id`، `message_sentiments.message_id`، `message_sentiments.conversation_id`، `topup_purchases.subscription_id`، `channel_capacity_reductions.topup_purchase_id`.

**موقف المشروع:** `docs/AUTHORIZATION.md` §6.19 يقول إن ترك بعض العلاقات بلا composite **قرار مقصود** لتقليل تكلفة الكتابة، والتعليق فوق `campaigns` يصف `template_id` بأنه "accepted residual" (`app/db/models/campaign.py:355`).

**ملاحظات هذا التدقيق:**

- القيم القادمة من الطلب في الحملات يتحقق منها الكود عبر repositories مقيدة بالـ tenant (`app/services/campaign_service.py:796` و‎`:800`‎ و‎`:801`‎).
- المشروع سجل خطأ حقيقيًا سابقًا من هذا النوع: `follow_ups.lead_id` كان يقبل lead من شركة أخرى، وأُصلح في migration 0068. الدرس المكتوب في ADR-100 أن أي معرف يأتي من جسم الطلب يجب أن يكون composite.
- `campaigns.template_id` يأتي من الطلب، ولذلك هو أول ما يستحق composite key بحسب قاعدة المشروع نفسها.
- ADR-115 يقول إن المفاتيح المركبة موجودة "on every tenant-owned relation" (`DECISIONS.md:5966`)، وهذا لا يطابق الواقع ولا يطابق `docs/AUTHORIZATION.md`.

### 3.3 غياب الطبقة الثانية (ARCH-09)

- لا يوجد Row-Level Security. القرار موثق في ADR-115، والتصميم المؤجل في ADR-185.
- يوجد 161 SQL statement في الـ services و57 في `platform` خارج الـ repository المقيد. قراءة آلية وجدت 33 موضعًا لا يظهر فيها `tenant_id`، وأغلبها عابر للشركات عن قصد: حدود الـ portfolio في Meta، والـ webhooks، وأوامر المشغّل، ولوحة المنصة.
- المشروع نفسه أثبت في probe داخل ADR-185 أن استعلامًا بلا filter يعيد صفوف شركتين.

**المعنى العملي:** خطأ برمجي واحد في استعلام جديد يكفي لكشف بيانات، ولا توجد طبقة تحته توقفه. هذا خطر متوسط لأن الاختبارات والمراجعة قوية، لكنه الأعلى أثرًا لو حدث.

---

## 4. الهوية والجلسات

| العنصر | التنفيذ | التقييم |
|---|---|---|
| كلمة المرور | argon2، وhash وهمي للحسابات غير الموجودة لمنع كشفها بالتوقيت | قوي |
| Access token | JWT HS256 لمدة 15 دقيقة، بـ issuer وaudience ونوع ومعرف وإصدار | قوي |
| Refresh token | 14 يومًا، يُستخدم مرة واحدة (`app/core/token_store.py:88`)، وإعادة استخدامه تنهي كل الجلسات | قوي |
| تعطل Redis | الدخول بكلمة المرور والخروج من كل الأجهزة يعملان، والتجديد والخروج العادي يرفضان بـ 503 بدل التساهل | صحيح ومختبَر |
| الإلغاء الفوري | `token_version` يُقارن في كل request | قوي |
| تخزين المتصفح | الـ access token في الذاكرة، والـ refresh في cookie بـ ‎`__Host-`‎ وHttpOnly وSameSite=Strict | قوي |
| Google OIDC | state يُستخدم مرة واحدة، وnonce، وPKCE، وربط بالمتصفح | قوي |
| Invitations وpassword reset | تُخزن كـ hash، بانتهاء صلاحية، وتُستخدم مرة واحدة | قوي |
| MFA | غير موجود لأي مستخدم (`docs/AUTH.md:96`) | ناقص |

**تدوير `JWT_SECRET` (ARCH-18):** لا يوجد `kid` داخل الـ token، ولذلك تغيير المفتاح ينهي كل الجلسات دفعة واحدة (`docs/RUNBOOK.md:880`). هذا مقبول في حالة تسريب، ومزعج كصيانة دورية.

---

## 5. الصلاحيات

### 5.1 الشركات

الـ 165 route الخاصة بالـ workspace: 80 لأي عضو، و62 لـ admin أو owner، و23 للـ owner فقط. الكتابة المتاحة لأي عضو تخص عمله اليومي: المحادثات والـ leads والمتابعات. لم يُعثر على route مكشوف بالخطأ.

الـ routes بلا جلسة مستخدم عددها 19، وكلها لها سبب: صحة النظام، والدخول، والدعوات، والـ webhooks الموقعة، وبث الأحداث بـ ticket.

### 5.2 طاقم المنصة (ARCH-08)

نقاط جيدة:

- الدور يُمنح بأمر تشغيلي فقط ومسجل (ADR-094).
- قراءة بيانات الشركات تُسجل في نفس الـ transaction، وتفشل العملية إذا فشل التسجيل (ADR-095، `app/platform/access_audit.py`).

الفجوات:

| الفجوة | الدليل | الأثر |
|---|---|---|
| لا MFA | `docs/API.md:1238` | كلمة مرور واحدة مسروقة تفتح كل الشركات |
| لا إعادة تأكيد هوية قبل العمليات الخطرة | الـ reauth proof مخصص لحذف الحساب فقط (`app/core/reauth.py:41`) | جلسة مفتوحة تكفي للتعليق والإلغاء وتغيير الأسعار |
| لا rate limit على كل الـ 74 route | حصر الـ routes، ولا يوجد `limit_req` في `nginx/nginx.conf` | لا شيء يبطئ سحب البيانات أو التخمين |

هذه الحسابات هي الأعلى صلاحية في النظام، ولذلك صُنفت High رغم عدم وجود استغلال معروف.

---

## 6. الـ API والواجهة

| العنصر | الحالة |
|---|---|
| Input validation | Pydantic لكل طلب، وحدود طول وحجم |
| CSRF | لا cookies على الـ API. مسارات الجلسة في Next تتحقق من Origin وSec-Fetch-Site وheader خاص |
| CORS | قائمة صريحة |
| CSP | nonce لكل طلب (`frontend/apps/web/proxy.ts:36`)، ونطاقات Meta مسموحة في صفحة Embedded Signup فقط |
| أخطاء الإنتاج | بلا stack traces، والوثائق التفاعلية مغلقة |
| ‎`/metrics`‎ | بلا authentication بقرار (ADR-070)، ومحجوب من nginx (`nginx/nginx.conf:188`) |
| `X-Request-ID` | يُقبل من العميل كما هو (`app/core/middleware.py:32`)، وnginx يستبدله. أثره محدود (ARCH-31) |

---

## 7. الـ webhooks

| المزود | الحماية |
|---|---|
| WhatsApp | HMAC على الـ raw body بمقارنة ثابتة الزمن. بلا secret في بيئة عامة يعطي 503 ولا يقبل شيئًا (`app/api/v1/webhooks.py:72`) |
| Paymob | HMAC، والـ tenant يُقرأ من سجل الدفع عندنا وليس من الطلب |
| Resend | توقيع بـ timestamp وسماحية 5 دقائق (`app/integrations/email/signature.py:42`) |

الشركة تُحدد من رقم الـ WhatsApp المسجل، وليس من رقم العميل. هذا صحيح.

---

## 8. الأسرار والتشفير

| النوع | الوضع |
|---|---|
| Tokens الخاصة بـ Meta لكل شركة | AES-256-GCM مع key id وربط بالسياق، ويرفض العمل بلا مفتاح |
| أسرار التشغيل | environment variables، وكل عملية تأخذ ما تحتاجه فقط، ويفرض ذلك اختبار |
| رسائل العملاء وبياناتهم | مخزنة كنص في PostgreSQL. لا يوجد تشفير على مستوى التطبيق، ولم تُوثق حماية قرص القاعدة: **غير معروف** |
| النسخ الاحتياطي | التشفير عند التخزين إجباري في سكربت الرفع (`docs/BACKUP.md:212`) |
| الـ logs | redaction بأسماء الحقول فقط (`app/core/logging.py:33`)، فلا يحمي سرًا مكتوبًا داخل نص رسالة (ARCH-31) |
| النقل الداخلي | بلا TLS بين الحاويات على نفس الـ host |
| النقل الخارجي | TLS يحتاج تفعيلًا يدويًا (ARCH-05) |
| secret manager | غير موجود (ARCH-19) |

---

## 9. أمن قاعدة البيانات والبنية التحتية

- دوران منفصلان: واحد للـ migrations وواحد للتشغيل، والأخير بلا صلاحيات إدارية وبـ `NOBYPASSRLS` (`scripts/provision_runtime_db_role.py:76`).
- دور التشغيل لا يستطيع تعديل أو حذف `audit_logs`.
- triggers تمنع تغيير الأسعار المنشورة والفواتير المسواة.
- لا SQL مبني من نصوص المستخدم. SQLAlchemy في كل مكان.
- nginx هو الخدمة الوحيدة التي تنشر منافذ: 80 للعموم، و8443 على loopback فقط (`docker-compose.prod.yml:713`، `docker-compose.prod.yml:722`). PostgreSQL وRedis وPrometheus وAlertmanager غير منشورة خارج الشبكة الداخلية.
- النشر عبر SSH مع host key مثبّت مسبقًا، فلا يُقبل host مجهول (‎`.github/workflows/deploy.yml:218`‎).
- حاويات التطبيق بمستخدم غير root و`cap_drop: ALL` و`no-new-privileges`.
- من يملك صلاحية SSH على الـ host، ومن يملك حسابات المزودين: **غير معروف**.

---

## 10. أمن الـ AI

| الخطر | الحماية |
|---|---|
| Prompt injection من العميل أو المستند | النص المسترجع بيانات وليس تعليمات، والأدوات محددة مسبقًا، والصلاحية تُقرأ من القاعدة وقت التنفيذ (`app/agents/orchestrator.py:1263`) |
| تنفيذ أداة غير مسموحة | أدوات مسجلة فقط، وعددها 4 |
| تسرب بين الشركات في الـ RAG | كل بحث يمر من builder واحد مقيد بالـ tenant، واختبار مخصص |
| اختلاق أسعار | فحص الأرقام غير المدعومة (`app/services/number_grounding.py`)، والوضع الافتراضي **observe** أي تسجيل فقط (`app/core/config.py:551`) |
| بيانات العملاء عند OpenAI | `store: false`. شروط المعالجة نفسها: **غير معروف** هنا |

يستحق المراجعة قبل الإطلاق: هل يبقى فحص الأرقام على `observe` أم ينتقل إلى `strict` للشركات التي تعرض أسعارًا.

---

## 11. الـ supply chain وGitHub

| العنصر | الحالة |
|---|---|
| Python dependencies | lock بـ hashes |
| GitHub Actions | مثبتة بـ commit SHA |
| Frontend | `pnpm audit` وسياسة licenses في الـ CI |
| Images | مثبتة بالـ digest، وTrivy بعد البناء |
| **`pypdf` 6.21.4** | ثغرة `CVE-2026-150312` بدرجة HIGH ومصلحة في 7.2.0، والقيد في `pyproject.toml:46` يمنع الترقية (ARCH-07). القراءة تحدث في child process بحدود ذاكرة وCPU، وهذا يقلل الأثر ولا يلغيه. فحص Trivy داخل `deploy.yml` يستخدم نفس الحدود، فسيرفض أي إصدار بهذه النسخة |
| **`security.yml`** | فشل في 18 من 19 تشغيلًا مجدولًا على `main` ضمن آخر 40 تشغيلًا. الأسباب ثلاثة: `pypdf`، و`black` 26.5.1 وهي أداة تطوير فقط، و40 نتيجة gitleaks. رُوجعت النتائج الـ 40 بالشكل دون عرض قيمها: قيم اختبار وأمثلة وثائق وdigests مولّدة، ولا سر حقيقي بينها |
| **نطاق الفحص** | الفحص المجدول يعمل على `main` المتأخر 1005 commits. آخر فحص للـ branch الفعلي كان في 2026-11-06 وفشل |
| **الـ repository** | عام، و`main` بلا حماية، وبيئة `production` بلا مراجعين. نشر `main` ينتظر نجاح الـ CI، لكن tag باسم ‎`v*`‎ أو تشغيلًا يدويًا ينشر دون انتظاره (ARCH-16) |

---

## 12. أولويات الأمن

الموجات هنا هي نفسها في [10-recommendations.md](10-recommendations.md#4-خارطة-الطريق).

| الأولوية | العمل | المعرف |
|---|---|---|
| الموجة 0: قبل أي إصدار | ترقية `pypdf` وإعادة `security.yml` إلى الأخضر، وتشغيله على الـ branch الفعلي | ARCH-07 |
| الموجة 0: قبل أي إصدار | حماية `main` ومراجع لبيئة `production` | ARCH-16 |
| الموجة 0: قبل أي إصدار | TLS داخل الـ repository وليس على الـ host فقط | ARCH-05 |
| الموجة 1: قبل أول عميل | rate limit على ‎`/platform/*`‎، وإعادة تأكيد الهوية للعمليات الخطرة | ARCH-08 |
| الموجة 2: قبل فتح الـ console | MFA لطاقم المنصة | ARCH-08 |
| الموجة 2 | RLS على جداول المعرفة أولًا حسب ADR-185، ثم التوسع | ARCH-09 |
| الموجة 2 | composite key لـ `campaigns.template_id` ثم الباقي حسب الخطر | ARCH-09 |
| الموجة 2 | `kid` للـ JWT، وأمر إعادة تشفير، وفصل الشبكات، وsecret files | ARCH-18، ARCH-19 |
| قرار منتج | وضع `strict` لفحص الأرقام | — |

---

## 13. ما لم يُختبر

- Penetration test خارجي.
- سلوك العزل تحت طلبات متزامنة من شركات كثيرة.
- إعدادات Meta وGoogle وPaymob وResend الفعلية.
- حماية قرص الـ host وصلاحيات SSH.
- أسرار لا تكتشفها قواعد gitleaks الحالية داخل تاريخ Git.

</div>
