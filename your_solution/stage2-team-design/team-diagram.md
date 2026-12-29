# דיאגרמת הצוות

התפקידים המלאים ב-`roles.md`. החצים מראים את סדר העבודה. בפועל הסוכנים לא מדברים זה עם זה, וכל הודעה עוברת דרך סוכן הנסיעות ונרשמת ביומן הריצה.
`people_limits` מופיע פעמיים כי הוא רץ בשתי קריאות נפרדות: התאמה לפני השיבוץ, ותקציב אחריו.
הצמתים הצהובים הם עצירות שבהן נועה מחליטה.

## מי מדבר עם מי

```mermaid
flowchart TD
    TA["סוכן הנסיעות<br/>travel_agent"]
    VT["מסגרת החופשה<br/>vacation_timeframe"] <--> TA
    PL["מגבלות המקום<br/>place_limits"] <--> TA
    PP["מגבלות המטיילים<br/>people_limits"] <--> TA
    PN["המשבץ<br/>planner"] <--> TA
    TA <-->|"שאלה והחלטה"| H(["נועה"])
    classDef human fill:#fff3cd,stroke:#b8860b,color:#191919
    class H human
```

## סדר העבודה

```mermaid
flowchart TD
    S["תרחיש"] --> VT["מסגרת החופשה<br/>vacation_timeframe"]
    VT -->|"אין יעד אפשרי"| HA(["נועה: עצירה א<br/>יעד או תקציב"])
    HA -->|"החלטה"| VT
    VT -->|"יעד, זמנים, תקציב שנשאר"| PL["מגבלות המקום<br/>place_limits"]
    PL -->|"מה פתוח ומתי"| PP["מגבלות המטיילים: התאמה<br/>people_limits"]
    PP -->|"מה חסום ולמי"| PN["המשבץ<br/>planner"]
    PN -->|"אי אפשר למלא"| HB(["נועה: עצירה ב<br/>סדר עדיפויות"])
    HB -->|"החלטה"| PP
    PN --> BU["מגבלות המטיילים: תקציב<br/>people_limits"]
    BU -->|"חריגה"| PN
    BU -->|"בתקציב"| TA["סוכן הנסיעות<br/>travel_agent"]
    TA --> OK{"נמצא כשל?"}
    OK -->|"לא"| OUT["תוכנית"]
    OK -->|"כן, עד 3 סבבים"| FIX["קריאה לבודק לפי סוג הכשל"]
    FIX -->|"מה מותר"| PN
    OK -->|"נגמרו הסבבים"| HB
    classDef human fill:#fff3cd,stroke:#b8860b,color:#191919
    class HA,HB human
```

## היררכיית הווטו

```mermaid
flowchart TD
    TA["סוכן הנסיעות<br/>travel_agent"]
    TA -->|"וטו"| VT["vacation_timeframe"]
    TA -->|"וטו"| PL["place_limits"]
    TA -->|"וטו"| PP["people_limits"]
    TA -->|"וטו"| PN["planner"]
    VT -->|"וטו"| PN
    PL -->|"וטו"| PN
    PP -->|"וטו"| PN
```
