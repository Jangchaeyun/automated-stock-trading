export default function StatusCard({ label, value, tone = "neutral" }) {
  return (
    <section className={`card tone-${tone}`}>
      <p className="card-label">{label}</p>
      <p className="card-value">{value}</p>
    </section>
  );
}
