import { ImageResponse } from "next/og";
export const size = { width: 1200, height: 630 };
export const contentType = "image/png";
export const alt = "Threads Radar — trending on Threads, no token required";
export default function Og() {
  return new ImageResponse(
    (<div style={{ width: "100%", height: "100%", display: "flex", flexDirection: "column",
      justifyContent: "center", padding: 80, background: "#0a0a0c", color: "#fff",
      fontFamily: "sans-serif" }}>
      <div style={{ fontSize: 34, color: "#a1a1aa", marginBottom: 18 }}>THREADS RADAR</div>
      <div style={{ fontSize: 72, fontWeight: 800, lineHeight: 1.05, letterSpacing: -2 }}>
        Trending on Threads, no token required.
      </div>
      <div style={{ fontSize: 30, color: "#a1a1aa", marginTop: 26 }}>
        Keyword spikes · rising terms · surging posts — every 30 minutes
      </div>
    </div>),
    size,
  );
}
