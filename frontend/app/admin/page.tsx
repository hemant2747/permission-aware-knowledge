/**
 * app/admin/page.tsx - route "/admin": index, safety counters, audit chain, evaluation (administrators).
 *
 * Purpose : static shell; the console loads its data in the browser with the user's token. Non-admins get an
 *           explanation; the backend refuses them (403) anyway.
 * Outcome : <AdminConsole />
 * Used by : Next.js route /admin (top navigation, admins only).
 * Uses    : components/Protected.tsx (sign-in gate), components/AdminConsole.tsx.
 */
import type { Metadata } from "next";
import AdminConsole from "@/components/AdminConsole"; // the console
import Protected from "@/components/Protected"; // sign-in gate

export const metadata: Metadata = { title: "Admin" }; // tab title

export default function AdminPage() {  // Next.js renders it for /admin
  return (  // the Admin page
    <Protected>{/* only for signed-in users (the console itself checks the Admin role) */}
      <AdminConsole />{/* index, safety, audit chain and evaluation */}
    </Protected>
  );
}
