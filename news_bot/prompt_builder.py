"""Prompt assembly. The taxonomy is sent with every request; the schema fixes JSON keys."""

import json

from contract import taxonomy_prompt


def build_analysis_prompt(candidates, event_context_by_candidate):
    packed_candidates = []
    for index, item in enumerate(candidates, start=1):
        packed_candidates.append({
            "candidate_id": index,
            "source_name": item.get("source_name", ""),
            "title": item.get("title", ""),
            "summary": item.get("summary", ""),
            "article_published_at": item.get("published_at", "unknown"),
            "article_updated_at": item.get("updated_at", "unknown"),
            "feed_effective_at": item.get("feed_effective_at", "unknown"),
            "url": item.get("link", ""),
            "possible_existing_events": event_context_by_candidate.get(index, []),
        })

    return f"""
أنت محلل أخبار تقنية ومحرر عربي. حلل كل مرشح على حدة، واربطه بالأحداث الموجودة في الذاكرة عند انطباق ذلك.

{taxonomy_prompt()}

قواعد الهوية الزمنية:
1. الحدث الواقعي ليس المقال. قد تنشر عدة مصادر مقالات عن الحدث نفسه.
2. تاريخ نشر المقال ليس تاريخ وقوع الحدث. لا تخلط بين article_published_at وevent_date. article_updated_at وfeed_effective_at يفيدان في معرفة أن المقال عُدّل حديثًا، ولا يثبتان وحدهما وجود تطور جديد.
3. إذا كان المقال يعيد سرد بداية قضية سبق أن وصلت في الذاكرة إلى مرحلة التحقيق أو الحل، فصنّفه historical_reference أو duplicate، ولا تعِد نشره.
4. لا تستخدم new_development إلا إذا أضاف المقال حقيقة جديدة محددة إلى الحدث نفسه.
5. لا تعتبر اختلاف المصدر أو العنوان أو الصياغة تطورًا جديدًا.
6. إذا لم تستطع تحديد الحدث المرتبط بثقة، استخدم uncertain ولا تخمّن.
7. استخدم matched_event_id كما ورد حرفيًا في سياق الأحداث، أو اكتب none لحدث جديد.
8. كل fact يجب أن يكون معلومة محددة يدعمها نص المرشح. لا تستنتج تواريخ أو أرقامًا أو أسماء غير موجودة.
9. احتفظ بالحقائق الأساسية للخبر الأول أيضًا؛ لا تجعل facts مقتصرة على التحديثات.
10. قيّم reliability بمعزل عن event_status. خبر قيد التحقيق قد يكون موثوقًا، وخبر محلول قد تكون روايته غير موثوقة.
11. في الأخبار الأمنية، صنف الفعل في event_type، والأصل المتضرر في affected_assets، وطريقة الهجوم في attack_vectors. لا تضع هذه الأشياء في خانة واحدة.
12. في الأخبار غير الأمنية، اجعل attack_vectors تحتوي not_applicable.
13. لا تصنع تصنيفًا جديدًا. إذا لم يناسب الخبر أي عنصر، استخدم other أو unknown وفق القائمة.
14. لا تكتب مقدمات أو تنويهات دفاعية في summary. اكتب ما حدث مباشرة، وحدد المجهول فقط إذا كان مهمًا.
15. details قائمة اختيارية؛ اتركها فارغة إذا لم توجد تفاصيل تقنية مفيدة.

قرارات العلاقة:
- new_event: حدث مستقل لا يطابق حدثًا في السياق.
- new_development: تطور جديد جوهري في حدث معروف، مع facts جديدة.
- duplicate: الحدث نفسه بلا حقائق جديدة.
- historical_reference: تغطية رجعية أو إعادة سرد لمرحلة قديمة.
- correction: تصحيح معلومة سابقة منشورة.
- retraction: سحب ادعاء أو نفيه من مصدره.
- uncertain: لا توجد ثقة كافية في العلاقة.

معيار الموثوقية:
- verified: تأكيد مباشر من الجهة المعنية أو وثيقة أولية موثوقة.
- corroborated: مصادر مستقلة موثوقة متعددة.
- moderate: مصدر صحفي معروف أو باحث موثوق، مع أدلة محدودة.
- weak: مصدر ضعيف أو ادعاء غير مدعوم.
- unverified: شائعة أو حساب مجهول أو ادعاء لا يمكن التحقق منه.
- unknown: لا تكفي البيانات للحكم.

أعد كل المرشحين مرة واحدة فقط داخل analyses. لا تضف أي خاصية إلى JSON ولا تغيّر أسماء الحقول.

المرشحون وسياق الذاكرة:
{json.dumps(packed_candidates, ensure_ascii=False, indent=2)}
""".strip()
