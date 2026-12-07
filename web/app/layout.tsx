import type { Metadata } from "next";
import { Inter } from "next/font/google";
import "./globals.css";

const inter = Inter({ subsets: ["latin"], variable: "--font-inter", weight: ["400", "500", "600"] });

export const metadata: Metadata = { title: "Cloud agent", description: "Give an agent a task; it opens a pull request." };

export default function Layout({ children }: { children: React.ReactNode }) {
  return <html lang="en" className={inter.variable}><body className="font-sans">{children}</body></html>;
}
