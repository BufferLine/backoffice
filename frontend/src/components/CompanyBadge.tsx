"use client";

import Link from "next/link";
import { useSyncExternalStore } from "react";
import { getCompany, subscribeCompany } from "@/lib/company";

// Which company this tab acts for, on every page (shown only once one was chosen).
export default function CompanyBadge() {
  const company = useSyncExternalStore(subscribeCompany, getCompany, () => null);
  if (!company) return null;
  return (
    <Link
      href="/settings"
      className="fixed bottom-4 right-4 z-50 rounded-full border border-slate-300 bg-white/90 px-3 py-1 text-xs font-medium text-slate-700 shadow-sm backdrop-blur hover:bg-white"
      title="Company this tab acts for — click to switch"
    >
      Company: {company}
    </Link>
  );
}
