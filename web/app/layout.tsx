import type { Metadata } from "next";
import "./globals.css";
import { Providers } from "@/components/providers";
import { Nav } from "@/components/nav";

export const metadata: Metadata = { title: "Factory", description: "A durable, self-steering software factory" };

const themeScript = `(function(){try{var m=localStorage.getItem('factory-theme')||'system';var d=m==='dark'||(m==='system'&&matchMedia('(prefers-color-scheme: dark)').matches);if(d)document.documentElement.classList.add('dark')}catch(e){}})()`;

export default function RootLayout({ children }: { children: React.ReactNode }) {
  return (
    <html lang="en" suppressHydrationWarning>
      <head>
        <script dangerouslySetInnerHTML={{ __html: themeScript }} />
      </head>
      <body className="min-h-screen">
        <Providers>
          <div className="md:flex">
            <Nav />
            <main className="mx-auto min-w-0 max-w-screen-2xl flex-1 p-4">{children}</main>
          </div>
        </Providers>
      </body>
    </html>
  );
}
