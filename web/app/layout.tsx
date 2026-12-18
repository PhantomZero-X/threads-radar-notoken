import type { Metadata, Viewport } from "next";
import { SITE_URL } from "@/lib/data";
import "./globals.css";

export const metadata: Metadata = {
  metadataBase: new URL(SITE_URL),
  title: { default: "Threads Radar — trending on Threads, no token required",
           template: "%s · Threads Radar" },
  description: "Keyword spikes, rising terms and surging posts from public Threads pages. Indonesia watchlist plus Google Trends discovery, server-rendered every visit.",
  keywords: ["Threads trends", "trending Threads Indonesia", "Threads radar", "viral Threads", "social listening"],
  alternates: { canonical: "/" },
  robots: { index: true, follow: true },
  openGraph: { type: "website", siteName: "Threads Radar", url: "/",
    title: "Threads Radar — trending on Threads, no token required",
    description: "Keyword spikes, rising terms and surging posts from public Threads pages, updated every 30 minutes." },
  twitter: { card: "summary_large_image",
    title: "Threads Radar — trending on Threads, no token required",
    description: "Keyword spikes, rising terms and surging posts from public Threads pages, updated every 30 minutes." },
};

export const viewport: Viewport = {
  width: "device-width", initialScale: 1, viewportFit: "cover",
  themeColor: [{ media: "(prefers-color-scheme: dark)", color: "#09090b" },
               { media: "(prefers-color-scheme: light)", color: "#fafafa" }],
};

export default function RootLayout({ children }: { children: React.ReactNode }) {
  return (
    <html lang="en" data-theme="dark" suppressHydrationWarning>
      <body>{children}</body>
    </html>
  );
}
