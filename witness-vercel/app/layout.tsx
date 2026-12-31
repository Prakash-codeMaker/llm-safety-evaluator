export const metadata = {
  title: "GHOSTCAP Independent Evidence Witness",
  description: "Private, signed, independent agent execution evidence.",
};

export default function RootLayout({ children }: Readonly<{ children: React.ReactNode }>) {
  return (
    <html lang="en">
      <body>{children}</body>
    </html>
  );
}
