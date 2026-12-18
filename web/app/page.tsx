import type { Metadata } from "next";
import Dashboard from "@/components/Dashboard";
import { getState, SITE_URL } from "@/lib/data";

export const dynamic = "force-dynamic"; // true SSR: render per request

export async function generateMetadata(): Promise<Metadata> {
  const s = await getState();
  const top = s.keywords.slice(0, 6).map((k) => k.keyword).join(", ");
  const description = top
    ? `Trending on Threads now: ${top}. Keyword spikes, rising terms and surging posts, updated every 30 minutes. No Meta token required.`
    : "Threads trend tracking without a Meta token.";
  return { description, openGraph: { description }, twitter: { description } };
}

export default async function Page() {
  const state = await getState();
  const jsonLd = {
    "@context": "https://schema.org", "@type": "WebSite",
    name: "Threads Radar", url: SITE_URL, inLanguage: ["en", "id"],
    description: "Trending keywords, rising terms and surging posts on Threads.",
  };
  const itemList = {
    "@context": "https://schema.org", "@type": "ItemList",
    name: "Latest trending Threads posts",
    itemListElement: state.posts.slice(0, 10).map((p, i) => ({
      "@type": "ListItem", position: i + 1, url: p.url,
      name: (p.text || "").slice(0, 110),
    })),
  };
  return (
    <>
      <script type="application/ld+json"
        dangerouslySetInnerHTML={{ __html: JSON.stringify(jsonLd).replace(/</g, "\\u003c") }} />
      <script type="application/ld+json"
        dangerouslySetInnerHTML={{ __html: JSON.stringify(itemList).replace(/</g, "\\u003c") }} />
      <Dashboard initial={state} />
    </>
  );
}
