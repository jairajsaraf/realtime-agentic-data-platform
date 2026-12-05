import { pipeline } from "../lib/site-content";
export default function BuildSteps() {
    return <section className="build" aria-labelledby="build-title"><h2 id="build-title">Pipeline</h2><p className="how-intro">Flight data moves through these five stages, in this order.</p><ol className="how-list">{pipeline.map(({ step, fact }) => <li key={step}><strong>{step}</strong><span>{fact}</span></li>)}</ol></section>;
}
