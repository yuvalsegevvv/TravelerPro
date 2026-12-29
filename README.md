# TravelerPro: צוות סוכנים שמתכנן טיולים

## מה בניתי
צוות של חמישה סוכנים שמקבל תרחיש ומחזיר תוכנית טיול מלאה. אם אי אפשר לעמוד בכל האילוצים, הוא מחזיר חלופות ושאלה ללקוח. בתרחישים הלקוחה היא נועה, ואפשר לבחור מישהו אחר.

| סוכן | תפקיד | מודל |
|---|---|---|
| `travel_agent` | מנהל את הצוות, בודק את התוכנית הסופית ופונה ללקוח | Claude Sonnet 5.6 |
| `vacation_timeframe` | יעד, תחבורה, דרכונים ומסגרת זמן | Claude Haiku 5.5 |
| `place_limits` | מה פתוח, באיזה יום ובאילו שעות | Claude Haiku 5.5 |
| `people_limits` | מה מתאים לכל מטייל, ובקריאה נפרדת: תקציב ותקרות | Claude Haiku 5.5 |
| `planner` | חדרים ולוח ימים | Claude Haiku 5.5 |

**הקשר בין הסוכנים:** הם לא מדברים זה עם זה. הכול עובר דרך `travel_agent`, וכל סוכן מקבל רק את המידע שהוא צריך. כולם יכולים לפסול את `planner`, ורק `travel_agent` יכול לפסול את האחרים. פסילה תקפה רק אם הנתונים מוכיחים אותה, ויש עד 3 סבבי תיקון. [תרשים הזרימה](your_solution/stage4-travel-agent/flow.md)

## באיזה כלי
הפרויקט מבוסס קוד: Python. הקוד מריץ את סדר העבודה וקורא ל-Haiku ול-Sonnet באחת משתי דרכים, לפי בחירת המשתמש: Claude Code (`claude -p`) או ה-API של Claude. פונקציות בקוד מחשבות עובדות כמו מחירים, שעות ודרכונים, והמודלים מחליטים לפיהן. בזמן ריצה מודפס מה כל סוכן עושה. הפרויקט נבנה בעזרת Claude Code.

## איך מריצים
צריך Python 3.10 ומעלה, ואחת משתי האפשרויות:
- **Claude Code** [מותקן](https://code.claude.com/docs) ומחובר לחשבון, בלי מפתח API. זו ברירת המחדל אם הוא מותקן.
- **מפתח API**: מריצים `python -m pip install -r requirements.txt`, מעתיקים את `your_solution/yourProjectCode/.env.example` ל-`.env` באותה תיקייה וכותבים בו את המפתח (או מגדירים `ANTHROPIC_API_KEY`). השימוש מחויב לפי המפתח.

```bash
cd your_solution/yourProjectCode
python run_team.py            # כל ארבעת התרחישים, נשמר ב-your_solution/outputs
python run_team.py s4 --ask   # שואל מי הלקוח ואיך להריץ, מציג חלופות וממשיך לפי הבחירה
python check_outputs.py       # הבודק הרשמי
```

אפשר להוסיף ל-`run_team.py`: `--via api` (מפתח API), `--client dana` (הלקוח הוא מטייל אחר, או כל שם) ו-`--planner sonnet` (מהיר יותר).

---

חומרי האתגר בתיקייה `instructions_and_data/` הם קניינה של **Place IL**. אסור להעתיק אותם או להשתמש בהם מחוץ לאתגר ללא אישור מראש ובכתב. © Place IL
