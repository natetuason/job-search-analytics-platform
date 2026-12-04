"use client";

import Link from "next/link";
import { useState } from "react";
import { api, daysAgo, type CareersLinks, type Radar } from "@/lib/api";
import { Card, ErrorBox, Loading, RecBadge, useResource } from "@/components/ui";

const SHOW = 6;

/** Home-page sections built from my applications: more roles at those companies, and companies to watch. */
export function CompanyRadar() {
  const { data, error, reload } = useResource<Radar>(api.radar);
  if (error) return <ErrorBox error={error} onRetry={reload} />;
  if (!data) return <Loading />;
  if (!data.more_at.length && !data.keep_eyes_on.length) return null;
  return (
    <div className="grid gap-4 lg:grid-cols-2">
      <MoreAt data={data} />
      <KeepEyesOn data={data} />
    </div>
  );
}

function Section({ title, blurb, children, count }: {
  title: string; blurb: string; children: React.ReactNode; count: number;
}) {
  return (
    <Card className="space-y-3">
      <div>
        <h2 className="font-semibold">{title} <span className="text-sm font-normal text-zinc-500">({count})</span></h2>
        <p className="text-sm text-zinc-500">{blurb}</p>
      </div>
      {children}
    </Card>
  );
}

function ShowAll({ total, open, onToggle }: { total: number; open: boolean; onToggle: () => void }) {
  if (total <= SHOW) return null;
  return (
    <button onClick={onToggle} className="text-sm text-zinc-600 underline dark:text-zinc-400">
      {open ? "Show fewer" : `Show all ${total}`}
    </button>
  );
}

function CareersLinksRow({ links }: { links: CareersLinks | null }) {
  if (!links) return null;
  return (
    <span className="flex flex-wrap gap-x-3 text-xs">
      {links.early_careers && (
        <a className="text-teal-700 underline dark:text-teal-300" href={links.early_careers} target="_blank" rel="noreferrer">
          Early careers ↗
        </a>
      )}
      {links.careers && (
        <a className="text-zinc-600 underline dark:text-zinc-400" href={links.careers} target="_blank" rel="noreferrer">
          Careers site ↗
        </a>
      )}
    </span>
  );
}

function MoreAt({ data }: { data: Radar }) {
  const [open, setOpen] = useState(false);
  const companies = open ? data.more_at : data.more_at.slice(0, SHOW);
  return (
    <Section title="More at companies you've applied to" count={data.more_at.length}
      blurb="Open roles you haven't tracked that look like your applications, plus early-career programs the scorer recommends.">
      {data.more_at.length === 0 && <p className="text-sm text-zinc-500">Nothing new at those companies right now.</p>}
      <ul className="space-y-3">
        {companies.map((c) => (
          <li key={c.company_id} className="space-y-1">
            <div className="flex flex-wrap items-baseline justify-between gap-2">
              <p className="font-medium">
                {c.company}{" "}
                <span className="text-xs font-normal text-zinc-500">
                  you applied to {c.applications} role{c.applications > 1 ? "s" : ""}
                </span>
              </p>
              <CareersLinksRow links={c.careers} />
            </div>
            <ul className="space-y-0.5 border-l-2 border-zinc-200 pl-3 dark:border-zinc-700">
              {c.roles.map((r) => (
                <li key={r.id} className="flex flex-wrap items-center gap-x-2 text-sm">
                  <Link href={`/jobs/${r.id}`} className="hover:underline">{r.title}</Link>
                  {r.early_career && (
                    <span className="rounded bg-teal-50 px-1.5 text-xs text-teal-800 dark:bg-teal-950 dark:text-teal-300">Early career</span>
                  )}
                  {r.recommendation && <RecBadge rec={r.recommendation} />}
                  {r.like && <span className="text-xs text-zinc-500">like {r.like}</span>}
                </li>
              ))}
            </ul>
            {c.careers?.note && <p className="text-xs text-zinc-500">{c.careers.note}</p>}
          </li>
        ))}
      </ul>
      <ShowAll total={data.more_at.length} open={open} onToggle={() => setOpen(!open)} />
    </Section>
  );
}

function KeepEyesOn({ data }: { data: Radar }) {
  const [open, setOpen] = useState(false);
  const companies = open ? data.keep_eyes_on : data.keep_eyes_on.slice(0, SHOW);
  return (
    <Section title="Keep your eyes on" count={data.keep_eyes_on.length}
      blurb="Companies that posted roles like yours (or that you applied to) with nothing like them open right now. History starts when the app began collecting jobs.">
      {data.keep_eyes_on.length === 0 && <p className="text-sm text-zinc-500">No companies to watch yet.</p>}
      <ul className="space-y-3">
        {companies.map((c) => (
          <li key={c.company_id} className="space-y-0.5">
            <div className="flex flex-wrap items-baseline justify-between gap-2">
              <Link href={`/?${new URLSearchParams({ q: c.company, view: "all", rec: "" })}`} className="font-medium hover:underline">
                {c.company}
              </Link>
              <CareersLinksRow links={c.careers} />
            </div>
            <p className="text-xs text-zinc-500">
              {c.past_roles} past role{c.past_roles > 1 ? "s" : ""} like yours
              {c.applied > 0 && <> · you applied to {c.applied}</>}
              {c.early_career > 0 && <> · {c.early_career} early-career</>}
              {" "}· last seen {daysAgo(c.last_seen)}
            </p>
            <p className="text-sm text-zinc-700 dark:text-zinc-300">{c.titles.join(" · ")}</p>
            {c.careers?.note && <p className="text-xs text-zinc-500">{c.careers.note}</p>}
          </li>
        ))}
      </ul>
      <ShowAll total={data.keep_eyes_on.length} open={open} onToggle={() => setOpen(!open)} />
    </Section>
  );
}
