/**
 * app/page.tsx - route "/": ask a question.
 *
 * Purpose : the desk's home page. The page itself is a static shell; the desk (client component) asks the
 *           backend in the browser with the user's token, so every answer is computed in the user's own scope.
 * Outcome : <AskDesk />
 * Used by : Next.js route /.
 * Uses    : components/Protected.tsx (sign-in gate), components/AskDesk.tsx.
 */
import AskDesk from "@/components/AskDesk"; // question + answers
import Protected from "@/components/Protected"; // sign-in gate

export default function Home() {  // Next.js renders it for /
  return (  // the Ask page
    <Protected>{/* only for signed-in users */}
      <AskDesk />{/* the question box and the answers */}
    </Protected>
  );
}
