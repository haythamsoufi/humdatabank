"""Strings for the "How it works" flow chart. English is the key. Each value is (french, spanish, arabic)."""

from __future__ import annotations

ROWS: dict[str, tuple[str, str, str]] = {
    "How it works": ("Comment ça marche", "Cómo funciona", "كيف يعمل"),
    "How monitoring works": ("Comment fonctionne le suivi", "Cómo funciona el seguimiento", "كيف تعمل المتابعة"),
    "Automatic": ("Automatique", "Automático", "تلقائي"),
    "A person": ("Une personne", "Una persona", "شخص"),
    "LLM (AI)": ("LLM (IA)", "LLM (IA)", "نموذج لغوي (ذكاء اصطناعي)"),
    "No LLM": ("Sans LLM", "Sin LLM", "بدون نموذج لغوي"),
    "Get approved operations from GO": (
        "Récupérer les opérations approuvées dans GO",
        "Obtener las operaciones aprobadas de GO",
        "جلب العمليات المعتمدة من GO",
    ),
    "Every day at 05:10 UTC, or when someone clicks Sync from GO. It reads two public GO sources: DREFs and Imminent DREFs, and Emergency Appeals.": (
        "Chaque jour à 05:10 UTC, ou quand quelqu'un clique sur Synchroniser depuis GO. Deux sources publiques de GO sont lues : les DREF et DREF imminents, et les appels d'urgence.",
        "Cada día a las 05:10 UTC, o cuando alguien pulsa Sincronizar desde GO. Se leen dos fuentes públicas de GO: los DREF y DREF inminentes, y los llamamientos de emergencia.",
        "كل يوم عند 05:10 بالتوقيت العالمي، أو عند الضغط على مزامنة من GO. تُقرأ مصدران عامان من GO: طلبات صندوق الطوارئ (DREF) والاستباقية منها، ونداءات الطوارئ.",
    ),
    "Draft the monitoring plan": (
        "Rédiger le plan de suivi",
        "Preparar el plan de seguimiento",
        "إعداد مسودة خطة المتابعة",
    ),
    "DREF and Imminent DREF": ("DREF et DREF imminent", "DREF y DREF inminente", "صندوق الطوارئ (DREF) والاستباقي"),
    "Read the approved application": (
        "Lire la demande approuvée",
        "Leer la solicitud aprobada",
        "قراءة الطلب المعتمد",
    ),
    "GO already holds the sectors, indicators and activities.": (
        "GO contient déjà les secteurs, indicateurs et activités.",
        "GO ya contiene los sectores, indicadores y actividades.",
        "تحتوي GO بالفعل على القطاعات والمؤشرات والأنشطة.",
    ),
    "Build the plan by code": (
        "Construire le plan par le code",
        "Construir el plan con código",
        "بناء الخطة برمجياً",
    ),
    "One group per sector. Imminent DREFs use Early actions and Early response.": (
        "Un groupe par secteur. Les DREF imminents utilisent Actions précoces et Réponse précoce.",
        "Un grupo por sector. Los DREF inminentes usan Acciones tempranas y Respuesta temprana.",
        "مجموعة لكل قطاع. تستخدم العمليات الاستباقية الإجراءات المبكرة والاستجابة المبكرة.",
    ),
    "Find the operational strategy": (
        "Trouver la stratégie opérationnelle",
        "Encontrar la estrategia operativa",
        "العثور على الاستراتيجية التشغيلية",
    ),
    "GO has no approved plan for an appeal, only this document.": (
        "GO n'a pas de plan approuvé pour un appel, seulement ce document.",
        "GO no tiene un plan aprobado para un llamamiento, solo este documento.",
        "لا تملك GO خطة معتمدة للنداء، بل هذه الوثيقة فقط.",
    ),
    "LLM drafts the plan": (
        "Le LLM rédige le plan",
        "El LLM redacta el plan",
        "يصوغ النموذج اللغوي الخطة",
    ),
    "It reads the document and proposes sectors, indicators and activities. Needs AI draft reports switched on.": (
        "Il lit le document et propose des secteurs, indicateurs et activités. Les brouillons de rapport par IA doivent être activés.",
        "Lee el documento y propone sectores, indicadores y actividades. Requiere activar los borradores de informe con IA.",
        "يقرأ الوثيقة ويقترح القطاعات والمؤشرات والأنشطة. يتطلب تفعيل مسودات التقارير بالذكاء الاصطناعي.",
    ),
    "No draft yet? The plan starts with every Emergency indicator of the indicator bank, all switched on.": (
        "Pas encore de brouillon ? Le plan commence avec tous les indicateurs d'urgence de la banque d'indicateurs, tous activés.",
        "¿Aún sin borrador? El plan empieza con todos los indicadores de emergencia del banco de indicadores, todos activados.",
        "لا مسودة بعد؟ تبدأ الخطة بكل مؤشرات الطوارئ في بنك المؤشرات، وكلها مفعّلة.",
    ),
    "Monitor": ("Suivre", "Dar seguimiento", "المتابعة"),
    "Review and confirm the plan": (
        "Relire et confirmer le plan",
        "Revisar y confirmar el plan",
        "مراجعة الخطة وتأكيدها",
    ),
    "The team edits sectors, indicators and activities, or imports Excel. A validation user confirms.": (
        "L'équipe modifie les secteurs, indicateurs et activités, ou importe un fichier Excel. Un utilisateur de validation confirme.",
        "El equipo edita sectores, indicadores y actividades, o importa Excel. Un usuario de validación confirma.",
        "يعدّل الفريق القطاعات والمؤشرات والأنشطة أو يستورد ملف إكسل. ويؤكدها مستخدم الاعتماد.",
    ),
    "Reporting periods open": (
        "Les périodes de rapport s'ouvrent",
        "Se abren los períodos de informe",
        "فتح فترات التقارير",
    ),
    "Every two weeks for Imminent DREFs and operations of 60 days or less, otherwise monthly. A DREF counts from its start date, an appeal from the day its plan is confirmed.": (
        "Toutes les deux semaines pour les DREF imminents et les opérations de 60 jours ou moins, sinon chaque mois. Un DREF compte depuis sa date de début, un appel depuis le jour où son plan est confirmé.",
        "Cada dos semanas para los DREF inminentes y las operaciones de 60 días o menos; si no, cada mes. Un DREF cuenta desde su fecha de inicio y un llamamiento desde el día en que se confirma su plan.",
        "كل أسبوعين للعمليات الاستباقية والعمليات التي تبلغ مدتها 60 يوماً أو أقل، وإلا فشهرياً. يُحتسب DREF من تاريخ بدايته، والنداء من يوم تأكيد خطته.",
    ),
    "Report each period": (
        "Faire le rapport de chaque période",
        "Informar en cada período",
        "الإبلاغ في كل فترة",
    ),
    "A focal point updates activity progress on the project cycle and submits. Reminders and escalation run every day at 06:00 UTC.": (
        "Un point focal met à jour l'avancement des activités dans le cycle du projet, puis soumet. Les rappels et l'escalade s'exécutent chaque jour à 06:00 UTC.",
        "Un punto focal actualiza el avance de las actividades en el ciclo del proyecto y lo envía. Los recordatorios y la escalada se ejecutan cada día a las 06:00 UTC.",
        "يحدّث المنسق تقدم الأنشطة في دورة المشروع ثم يرسل التقرير. تعمل التذكيرات والتصعيد كل يوم عند 06:00 بالتوقيت العالمي.",
    ),
    "Narrative reports (operational update, final report)": (
        "Rapports narratifs (mise à jour opérationnelle, rapport final)",
        "Informes narrativos (actualización operativa, informe final)",
        "التقارير السردية (التحديث التشغيلي، التقرير النهائي)",
    ),
    "Choose how to write it": (
        "Choisir comment le rédiger",
        "Elegir cómo redactarlo",
        "اختيار طريقة الكتابة",
    ),
    "Written by the LLM": ("Rédigé par le LLM", "Redactado por el LLM", "يكتبه النموذج اللغوي"),
    "Written by hand": ("Rédigé à la main", "Redactado a mano", "يُكتب يدوياً"),
    "Tables and figures only": ("Tableaux et chiffres seulement", "Solo tablas y cifras", "جداول وأرقام فقط"),
    "LLM writes the chapters": (
        "Le LLM rédige les chapitres",
        "El LLM redacta los capítulos",
        "يكتب النموذج اللغوي الفصول",
    ),
    "It reads the monitoring records, the approved application, recent GO field reports, documents for this operation and the previous draft. It never sees names, contacts or community feedback.": (
        "Il lit les données de suivi, la demande approuvée, les rapports de terrain récents de GO, les documents de cette opération et le brouillon précédent. Il ne voit jamais les noms, les contacts ni les retours communautaires.",
        "Lee los registros de seguimiento, la solicitud aprobada, los informes de campo recientes de GO, los documentos de esta operación y el borrador anterior. Nunca ve nombres, contactos ni comentarios de la comunidad.",
        "يقرأ سجلات المتابعة والطلب المعتمد وتقارير GO الميدانية الحديثة ووثائق هذه العملية والمسودة السابقة. ولا يرى أبداً الأسماء أو بيانات الاتصال أو ملاحظات المجتمع.",
    ),
    "Edit and validate": ("Modifier et valider", "Editar y validar", "التعديل والاعتماد"),
    "The National Society edits the chapters, then validates the draft.": (
        "La Société nationale modifie les chapitres, puis valide le brouillon.",
        "La Sociedad Nacional edita los capítulos y luego valida el borrador.",
        "تعدّل الجمعية الوطنية الفصول ثم تعتمد المسودة.",
    ),
    "DREF: posted to GO as a draft (needs a GO API token).": (
        "DREF : envoyé à GO comme brouillon (jeton d'API GO requis).",
        "DREF: se envía a GO como borrador (requiere un token de API de GO).",
        "DREF: يُرسل إلى GO كمسودة (يتطلب رمز واجهة GO).",
    ),
    "Emergency Appeal: kept in the Databank. Download Word or PDF.": (
        "Appel d'urgence : conservé dans la Databank. Téléchargement en Word ou PDF.",
        "Llamamiento de emergencia: se conserva en la Databank. Descarga en Word o PDF.",
        "نداء الطوارئ: يبقى في قاعدة البيانات. يمكن تنزيله بصيغة وورد أو PDF.",
    ),
    "The LLM only drafts. People review and confirm every plan and report.": (
        "Le LLM ne fait que rédiger. Des personnes relisent et confirment chaque plan et chaque rapport.",
        "El LLM solo redacta. Las personas revisan y confirman cada plan e informe.",
        "يكتفي النموذج اللغوي بإعداد المسودات. ويراجع الأشخاص كل خطة وتقرير ويؤكدونها.",
    ),
    "Every day, or when someone clicks Sync from GO.": (
        "Chaque jour, ou quand quelqu'un clique sur Synchroniser depuis GO.",
        "Cada día, o cuando alguien pulsa Sincronizar desde GO.",
        "كل يوم، أو عند الضغط على مزامنة من GO.",
    ),
    "DREF plan": ("Plan DREF", "Plan DREF", "خطة الصندوق"),
    "Built by code from the approved application.": (
        "Construit par le code à partir de la demande approuvée.",
        "Lo construye el código a partir de la solicitud aprobada.",
        "تُبنى برمجياً من الطلب المعتمد.",
    ),
    "Appeal plan": ("Plan d'appel", "Plan del llamamiento", "خطة النداء"),
    "The language model reads the operational strategy.": (
        "Le modèle de langage lit la stratégie opérationnelle.",
        "El modelo de lenguaje lee la estrategia operativa.",
        "يقرأ النموذج اللغوي الاستراتيجية التشغيلية.",
    ),
    "Confirm the plan": ("Confirmer le plan", "Confirmar el plan", "تأكيد الخطة"),
    "The team reviews it. A validation user confirms.": (
        "L'équipe le relit. Un utilisateur de validation confirme.",
        "El equipo lo revisa. Un usuario de validación lo confirma.",
        "يراجعه الفريق. ويؤكده مستخدم الاعتماد.",
    ),
    "Routine reporting": ("Rapports courants", "Informes periódicos", "التقارير الدورية"),
    "Biweekly or monthly. A focal point files each period.": (
        "Toutes les deux semaines ou chaque mois. Un point focal dépose chaque période.",
        "Quincenal o mensual. Un punto focal presenta cada período.",
        "كل أسبوعين أو شهرياً. يقدّم المنسق تقرير كل فترة.",
    ),
    "Narrative": ("Récit", "Relato", "السرد"),
    "The language model, written by hand, or tables only.": (
        "Le modèle de langage, rédigé à la main, ou seulement les tableaux.",
        "El modelo de lenguaje, escrito a mano, o solo las tablas.",
        "النموذج اللغوي، أو كتابة يدوية، أو الجداول فقط.",
    ),
    "If AI": ("Si IA", "Si es IA", "عند اختيار الذكاء الاصطناعي"),
    "Optional": ("Facultatif", "Opcional", "اختياري"),
    "Reads the monitoring, the application, field reports and documents.": (
        "Lit le suivi, la demande, les rapports de terrain et les documents.",
        "Lee el seguimiento, la solicitud, los informes de campo y los documentos.",
        "يقرأ المتابعة والطلب والتقارير الميدانية والوثائق.",
    ),
    "The National Society edits, then validates.": (
        "La Société nationale modifie, puis valide.",
        "La Sociedad Nacional edita y luego valida.",
        "تعدّل الجمعية الوطنية ثم تعتمد.",
    ),
    "DREF report": ("Rapport DREF", "Informe DREF", "تقرير الصندوق"),
    "Posted to GO as a draft.": (
        "Envoyé à GO comme brouillon.",
        "Se envía a GO como borrador.",
        "يُرسل إلى GO كمسودة.",
    ),
    "Appeal report": ("Rapport d'appel", "Informe del llamamiento", "تقرير النداء"),
    "Stays in the Databank. Word or PDF.": (
        "Reste dans la Databank. Word ou PDF.",
        "Se queda en la Databank. Word o PDF.",
        "يبقى في قاعدة البيانات. وورد أو PDF.",
    ),
    "Operations update": ("Mise à jour des opérations", "Actualización de operaciones", "تحديث العمليات"),
    "Reports implementation progress, changes to activities, challenges and any revisions to the operation.": (
        "Rend compte de l'avancement, des changements d'activités, des difficultés et des révisions de l'opération.",
        "Informa del avance, de los cambios en las actividades, de los desafíos y de las revisiones de la operación.",
        "يعرض تقدم التنفيذ والتغييرات في الأنشطة والتحديات وأي تعديلات على العملية.",
    ),
    "Documents achievements, people reached, expenditure, challenges and lessons learned.": (
        "Présente les réalisations, les personnes atteintes, les dépenses, les difficultés et les enseignements.",
        "Documenta los logros, las personas alcanzadas, el gasto, los desafíos y las lecciones aprendidas.",
        "يوثّق الإنجازات والأشخاص الذين تم الوصول إليهم والإنفاق والتحديات والدروس المستفادة.",
    ),
    "Reports implementation progress, achievements, challenges, changes and financial information.": (
        "Rend compte de l'avancement, des réalisations, des difficultés, des changements et des informations financières.",
        "Informa del avance, de los logros, de los desafíos, de los cambios y de la información financiera.",
        "يعرض تقدم التنفيذ والإنجازات والتحديات والتغييرات والمعلومات المالية.",
    ),
    "Provides an overall account of implementation, achievements, expenditure and lessons learned.": (
        "Donne un compte rendu global de la mise en œuvre, des réalisations, des dépenses et des enseignements.",
        "Ofrece un recuento general de la ejecución, los logros, el gasto y las lecciones aprendidas.",
        "يقدّم عرضاً شاملاً للتنفيذ والإنجازات والإنفاق والدروس المستفادة.",
    ),
}
