import Script from "next/script";
import { Manrope, Noto_Sans_Devanagari } from "next/font/google";
import "./globals.css";

const sans = Manrope({ subsets: ["latin"], weight: ["300", "400"], variable: "--font-sans", display: "swap" });
const deva = Noto_Sans_Devanagari({ subsets: ["devanagari"], weight: ["300", "400"], variable: "--font-deva", display: "swap" });

export const metadata = {
  title: "Dhinchak Pooja",
  description: "A Hindi voice agent: it may not be perfect, but it will be popular.",
};

export const viewport = { width: "device-width", initialScale: 1, viewportFit: "cover", themeColor: "#151517" };

// The audio engine is plain browser JavaScript shared with the original test page (see
// scripts/sync-engine.sh). Loaded in order; the app checks it is ready before a call starts.
const ENGINE = ["voice-tone.js", "ambience.js", "call-recorder.js", "pipeline-stream.js", "phone-call.js"];

export default function RootLayout({ children }) {
  return (
    <html lang="en" className={`${sans.variable} ${deva.variable}`}>
      <body>
        {children}
        {ENGINE.map((f) => <Script key={f} src={`/engine/${f}`} strategy="afterInteractive" />)}
      </body>
    </html>
  );
}
