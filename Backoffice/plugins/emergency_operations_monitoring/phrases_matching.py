"""Strings for the DREF indicator-matching tab. English is the key. Each value is (french, spanish, arabic)."""

from __future__ import annotations

ROWS: dict[str, tuple[str, str, str]] = {
    "From DREF": ("Issu d'un DREF", "Procedente de un DREF", "من طلب صندوق"),
    "Started as a DREF. Stages stored:": (
        "A commencé comme un DREF. Étapes enregistrées :",
        "Comenzó como un DREF. Etapas guardadas:",
        "بدأت كطلب من الصندوق. المراحل المحفوظة:",
    ),
    "Started as a DREF": ("A commencé comme un DREF", "Comenzó como un DREF", "بدأت كطلب من الصندوق"),
    "DREF stages stored:": ("Étapes DREF enregistrées :", "Etapas del DREF guardadas:", "مراحل الصندوق المحفوظة:"),
    "Indicator matching": ("Correspondance des indicateurs", "Correspondencia de indicadores", "مطابقة المؤشرات"),
    "Indicator in the DREF": ("Indicateur du DREF", "Indicador del DREF", "المؤشر في طلب الصندوق"),
    "Indicator bank": ("Banque d'indicateurs", "Banco de indicadores", "بنك المؤشرات"),
    "Unit": ("Unité", "Unidad", "الوحدة"),
    "Match": ("Correspondance", "Correspondencia", "المطابقة"),
    "Matched": ("Apparié", "Coincide", "مطابق"),
    "Temporarily matched": ("Apparié provisoirement", "Coincidencia provisional", "مطابق مؤقتًا"),
    "No match": ("Aucune correspondance", "Sin coincidencia", "لا توجد مطابقة"),
    "Match rate": ("Taux de correspondance", "Tasa de coincidencia", "نسبة المطابقة"),
    "DREFs": ("DREF", "DREF", "طلبات الصندوق"),
    "By sector": ("Par secteur", "Por sector", "حسب القطاع"),
    "By DREF": ("Par DREF", "Por DREF", "حسب الطلب"),
    "Detailed list": ("Liste détaillée", "Lista detallada", "القائمة التفصيلية"),
    "Search": ("Rechercher", "Buscar", "بحث"),
    "Search appeal, country, sector, or indicator": (
        "Rechercher un appel, un pays, un secteur ou un indicateur",
        "Buscar apelación, país, sector o indicador",
        "البحث عن نداء أو بلد أو قطاع أو مؤشر",
    ),
    "All": ("Tous", "Todos", "الكل"),
    "Filter": ("Filtrer", "Filtrar", "تصفية"),
    "Reset": ("Réinitialiser", "Restablecer", "إعادة التعيين"),
    "Previous": ("Précédent", "Anterior", "السابق"),
    "Next": ("Suivant", "Siguiente", "التالي"),
    "Times": ("Occurrences", "Veces", "المرات"),
    "No DREFs to analyse yet": (
        "Aucun DREF à analyser pour le moment",
        "Todavía no hay DREF que analizar",
        "لا توجد طلبات صندوق للتحليل بعد",
    ),
    "No indicators to show": ("Aucun indicateur à afficher", "No hay indicadores que mostrar", "لا توجد مؤشرات للعرض"),
    "No indicators from GO": ("Aucun indicateur de GO", "Sin indicadores de GO", "لا توجد مؤشرات من GO"),
    "Every indicator has a match": (
        "Chaque indicateur a une correspondance",
        "Todos los indicadores tienen coincidencia",
        "لكل مؤشر مطابقة",
    ),
    "Titles with no match, most frequent first": (
        "Intitulés sans correspondance, les plus fréquents d'abord",
        "Títulos sin coincidencia, los más frecuentes primero",
        "العناوين بلا مطابقة، الأكثر تكرارًا أولًا",
    ),
    "Sector not in the indicator bank": (
        "Secteur absent de la banque d'indicateurs",
        "Sector ausente del banco de indicadores",
        "القطاع غير موجود في بنك المؤشرات",
    ),
    "{count} without indicators from GO": (
        "{count} sans indicateurs de GO",
        "{count} sin indicadores de GO",
        "{count} بلا مؤشرات من GO",
    ),
    "Each DREF application names its indicators. This compares them with the indicator bank, on the current monitoring plan of every DREF you can see. Emergency Appeals are left out: they take their indicators from the bank.": (
        "Chaque demande de DREF nomme ses indicateurs. Cette vue les compare à la banque d'indicateurs, sur le plan de suivi en cours de chaque DREF que vous pouvez voir. Les appels d'urgence sont exclus : ils reprennent leurs indicateurs de la banque.",
        "Cada solicitud de DREF nombra sus indicadores. Esta vista los compara con el banco de indicadores, según el plan de seguimiento en curso de cada DREF que puede ver. Los llamamientos de emergencia quedan fuera: toman sus indicadores del banco.",
        "يسمّي كل طلب في صندوق الاستجابة للكوارث مؤشراته. تقارنها هذه الصفحة ببنك المؤشرات على خطة المتابعة الحالية لكل طلب يمكنكم الاطلاع عليه. نداءات الطوارئ مستبعدة لأنها تأخذ مؤشراتها من البنك.",
    ),
    "Matched: the title is an emergency indicator of the same sector in the bank. Temporarily matched: a GO wording that a temporary rule linked to a bank indicator. No match: nothing in the bank corresponds to the title.": (
        "Apparié : l'intitulé est un indicateur d'urgence du même secteur dans la banque. Apparié provisoirement : une formulation de GO qu'une règle temporaire a reliée à un indicateur de la banque. Aucune correspondance : rien dans la banque ne correspond à l'intitulé.",
        "Coincide: el título es un indicador de emergencia del mismo sector en el banco. Coincidencia provisional: una redacción de GO que una regla temporal vinculó a un indicador del banco. Sin coincidencia: nada en el banco corresponde al título.",
        "مطابق: العنوان مؤشر طوارئ من القطاع نفسه في البنك. مطابق مؤقتًا: صياغة من GO ربطتها قاعدة مؤقتة بمؤشر في البنك. لا توجد مطابقة: لا شيء في البنك يوافق العنوان.",
    ),
}
