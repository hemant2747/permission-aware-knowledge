/**
 * components/Marks.tsx - the two small marks that carry K1's permission model on every screen.
 *
 * Purpose : ClearanceTicks draws a user's clearance as four ticks (levels 0..3; filled up to the level), so
 *           "clearance 1 of 3" can be read at a glance next to a name. SensitivityMark labels a document's
 *           sensitivity with its name and a square in the level's colour (the name is always there - colour is
 *           never the only signal). Together they show why a user can or cannot read something.
 * Outcome : <ClearanceTicks level={1} />, <SensitivityMark level={3} />.
 * Used by : components/ScopeLine.tsx, components/AnswerView.tsx, components/DocumentRegister.tsx,
 *           components/DocumentReader.tsx, app/login/page.tsx.
 * Uses    : lib/format.ts (sensitivityName).
 */
import { sensitivityName } from "@/lib/format"; // level names

/** Four ticks, the first `level + 1` filled (level 0 = one tick: public documents only). */
export function ClearanceTicks({ level }: { level: number }) {  // used by app/login/page.tsx, components/ScopeLine.tsx
  return (
    <span className="ticks" role="img" aria-label={`Clearance ${level} of 3`}>
      {[0, 1, 2, 3].map((i) => (
        <span key={i} className={i <= level ? "tick tick-on" : "tick"} />
      ))}
    </span>
  );
}

/** "Restricted" in the restricted colour, with a square of the same colour. */
// used by components/AnswerView.tsx, components/DocumentReader.tsx, components/DocumentRegister.tsx
export function SensitivityMark({ level }: { level: number }) {
  const safe = level >= 0 && level <= 3 ? level : 3; // unknown levels count as restricted (fail closed)
  return (
    <span className={`sens sens-${safe}`}>
      <span className="sens-dot" style={{ background: "currentColor" }} aria-hidden="true" />
      {sensitivityName(safe)}
    </span>
  );
}
