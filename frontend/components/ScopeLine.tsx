/**
 * components/ScopeLine.tsx - the permission scope an answer is computed in, shown above the question.
 *
 * Purpose : K1 gives different people different answers to the same question - on purpose. This line makes
 *           the reason visible before anyone asks: who you are signed in as, which company (tenant), which
 *           groups, and how far your clearance reaches. It shows only the user's OWN scope - never what exists
 *           beyond it.
 * Outcome : "Answering as Erin Walsh, Intern | Company acme | Groups all-staff | Clearance [ticks] up to Internal"
 * Used by : components/AskDesk.tsx, components/DocumentRegister.tsx.
 * Uses    : components/Marks.tsx, lib/format.ts, lib/types.ts (Me).
 */
import { groupList, sensitivityName } from "@/lib/format"; // wording
import type { Me } from "@/lib/types"; // the signed-in user
import { ClearanceTicks } from "./Marks"; // clearance meter

export default function ScopeLine({ user }: { user: Me }) {  // used by components/AskDesk.tsx, components/DocumentRegister.tsx
  return (
    <div className="scope" aria-label="Your access">
      <span className="scope-who">
        Answering as {user.name || user.id}
        {user.title ? `, ${user.title}` : ""}
      </span>
      <span className="scope-part">
        Company <span className="scope-value">{user.tenant}</span>
      </span>
      <span className="scope-part">
        Groups <span className="scope-value">{groupList(user.groups)}</span>
      </span>
      <span className="scope-part">
        Clearance <ClearanceTicks level={user.clearance} />
        <span className="scope-value">up to {sensitivityName(user.clearance)}</span>
      </span>
    </div>
  );
}
