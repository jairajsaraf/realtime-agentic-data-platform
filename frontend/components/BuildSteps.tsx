import { pipeline } from "../lib/site-content";
export default function BuildSteps() {
    return <section className="build" aria-labelledby="build-title"><h2 id="build-title">How It Is Built</h2><ol>{pipeline.map(({ step, fact }) => <li key={step}><strong>{step}</strong><span>{fact}</span></li>)}</ol></section>;
}
