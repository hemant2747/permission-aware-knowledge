/**
 * app/system/page.tsx - route "/system": service status and configuration.
 *
 * Purpose : static shell; the status is loaded in the browser.
 * Outcome : <SystemStatus />
 * Used by : Next.js route /system (top navigation).
 * Uses    : components/Protected.tsx (sign-in gate), components/SystemStatus.tsx.
 */
import type { Metadata } from "next";
import Protected from "@/components/Protected"; // sign-in gate
import SystemStatus from "@/components/SystemStatus"; // service panels

export const metadata: Metadata = { title: "System" }; // tab title

export default function SystemPage() {  // Next.js renders it for /system
  return (  // the System page
    <Protected>{/* only for signed-in users */}
      <SystemStatus />{/* health of the frontend, backend and agent service */}
    </Protected>
  );
}
