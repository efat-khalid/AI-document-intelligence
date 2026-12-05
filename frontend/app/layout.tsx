import "./globals.css";
import Link from "next/link";
import type { ReactNode } from "react";

export const metadata = { title: "Document Intelligence", description: "AI invoice processing" };

export default function RootLayout({ children }: { children: ReactNode }) {
  return (
    <html lang="en">
      <body>
        <header className="topbar">
          <Link href="/" className="brand">◆ DocIntel</Link>
          <nav>
            <Link href="/">Documents</Link>
            <Link href="/review">Review queue</Link>
            <Link href="/search">Search</Link>
          </nav>
        </header>
        <main className="container">{children}</main>
      </body>
    </html>
  );
}
