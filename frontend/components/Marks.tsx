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
  return (  // four ticks, filled up to the clearance level
    // one image for screen readers: "Clearance 2 of 3"
    <span className="ticks" role="img" aria-label={`Clearance ${level} of 3`}>
      {[0, 1, 2, 3].map((i) => (  // levels 0 to 3
        <span key={i} className={i <= level ? "tick tick-on" : "tick"} />  // filled when the level is reached
      ))}
    </span>
  );
}

/** "Restricted" in the restricted colour, with a square of the same colour. */
// used by components/AnswerView.tsx, components/DocumentReader.tsx, components/DocumentRegister.tsx
export function SensitivityMark({ level }: { level: number }) {
  const safe = level >= 0 && level <= 3 ? level : 3; // unknown levels count as restricted (fail closed)
  return (  // dot + label in the sensitivity's colour
    <span className={`sens sens-${safe}`}>{/* sens-0 .. sens-3 pick the colour */}
      <span className="sens-dot" style={{ background: "currentColor" }} aria-hidden="true" />{/* the dot takes the text colour */}
      {sensitivityName(safe)}{/* e.g. "Confidential" (colour is never the only signal) */}
    </span>
  );
}
