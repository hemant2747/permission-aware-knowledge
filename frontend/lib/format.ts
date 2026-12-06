/**
 * lib/format.ts - small helpers so every screen names sensitivity, departments, scope and times the same way.
 *
 * Purpose : one vocabulary across the app: "Restricted" means sensitivity 3 everywhere, departments are spelled
 *           the same on the register and in the margin notes, and times are short and local.
 * Outcome : SENSITIVITY, sensitivityName(), departmentName(), sourceName(), groupList(), when(), shortHash(), ms(),
 *           percent(), passageAnchor().
 * Used by : components/*.tsx.
 */

/** Sensitivity levels as people say them (index = level). */
export const SENSITIVITY = ["Public", "Internal", "Confidential", "Restricted"] as const;

/** 2 -> "Confidential"; out-of-range values count as the most restrictive level (fail closed). */
export function sensitivityName(level: number): string {
  return SENSITIVITY[level] ?? SENSITIVITY[3]; // unknown = restricted
}

const DEPARTMENTS: Record<string, string> = {
  hr: "HR", // acronym
  finance: "Finance",
  engineering: "Engineering",
  legal: "Legal",
  security: "Security",
  operations: "Operations",
};

/** "hr" -> "HR", "finance" -> "Finance". */
export function departmentName(d: string): string {
  return DEPARTMENTS[d] ?? d.charAt(0).toUpperCase() + d.slice(1); // known or capitalised
}

const SOURCES: Record<string, string> = { confluence: "Confluence", sharepoint: "SharePoint", wiki: "Wiki" }; // spelled right

/** "sharepoint" -> "SharePoint". */
export function sourceName(src: string): string {
  return SOURCES[src] ?? src; // known or as given
}

/** ["all-staff", "finance"] -> "all-staff and finance"; three or more -> "a, b and c". */
export function groupList(groups: string[]): string {
  if (groups.length <= 1) return groups[0] ?? "no groups"; // zero or one
  return `${groups.slice(0, -1).join(", ")} and ${groups[groups.length - 1]}`; // natural list
}

/** ISO timestamp -> "14:04:57" today, "6 Dec, 14:04" otherwise (local time). */
export function when(iso: string): string {
  const d = new Date(iso); // parse
  if (Number.isNaN(d.getTime())) return iso; // not a date: show as is
  const today = new Date().toDateString() === d.toDateString(); // same day?
  return today
    ? d.toLocaleTimeString("en-GB", { hour: "2-digit", minute: "2-digit", second: "2-digit" }) // time only
    : `${d.toLocaleDateString("en-GB", { day: "numeric", month: "short" })}, ${d.toLocaleTimeString("en-GB", { hour: "2-digit", minute: "2-digit" })}`;
}

/** First 10 characters of a hash (enough to compare by eye). */
export function shortHash(h: string): string {
  return h.slice(0, 10); // prefix
}

/** 1234.5 -> "1.2 s", 42.3 -> "42 ms". */
export function ms(value: number): string {
  return value >= 1000 ? `${(value / 1000).toFixed(1)} s` : `${Math.round(value)} ms`; // human scale
}

/** 0.889 -> "89%". */
export function percent(x: number): string {
  return `${Math.round(x * 100)}%`; // whole percent
}

/** The id of a passage on the document page: "fin-004#0" -> "p-fin-004-0" (a "#" cannot be part of a URL fragment). */
export function passageAnchor(chunkId: string): string {
  return `p-${chunkId.replace(/[^A-Za-z0-9_-]/g, "-")}`; // safe fragment
}
