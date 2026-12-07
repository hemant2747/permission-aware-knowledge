/**
 * app/layout.tsx - the root layout: fonts, global styles, and the app shell around every page.
 *
 * Purpose : load the self-hosted fonts (no request to Google or any CDN - the desk works offline and leaks
 *           nothing about who opens it) and the stylesheet once, then wrap every page in AppShell, which handles
 *           sign-in state and the top navigation.
 * Outcome : <html><body><AppShell>{page}</AppShell></body></html>
 * Used by : Next.js (every route under app/).
 * Uses    : app/globals.css, components/AppShell.tsx, the @fontsource-variable packages.
 */
import type { Metadata } from "next";
import "@fontsource-variable/source-serif-4/opsz.css"; // reading face (answers, documents, titles), optical sizes
import "@fontsource-variable/source-serif-4/opsz-italic.css"; // italic (the refusal sentence)
import "@fontsource-variable/public-sans"; // interface face, weights 100-900
import "./globals.css"; // tokens and component styles
import AppShell from "@/components/AppShell"; // session + top bar

export const metadata: Metadata = {  // the browser tab's title and description for every page
  title: { default: "K1 knowledge desk", template: "%s - K1 knowledge desk" }, // browser tab titles
  description: "Answers from the company documents you are allowed to read, with every sentence cited.", // description
};

export default function RootLayout({ children }: Readonly<{ children: React.ReactNode }>) {  // Next.js wraps every page in it
  return (  // the HTML shell of every page
    <html lang="en">{/* English content */}
      <body>{/* the page body */}
        <AppShell>{children}</AppShell>{/* the top bar and navigation around the page's content */}
      </body>
    </html>
  );
}
