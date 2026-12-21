export const metadata = {
  title: "Live Operations Dashboard | Ummehiba Enterprises",
  robots: { index: false, follow: false },
};

export default function DashboardPage() {
  return (
    <main style={{ fontFamily: "system-ui", maxWidth: 760, margin: "8vh auto", padding: 24 }}>
      <p style={{ color: "#64748b", fontWeight: 600 }}>UMMEHIBA ENTERPRISES</p>
      <h1>Live Operations Dashboard</h1>
      <p>This dashboard endpoint is available. Live operational metrics are served only when the authenticated operations data source is connected.</p>
      <p><a href="/">Return to home</a></p>
    </main>
  );
}
