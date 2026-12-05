import { pipeline } from "../lib/site-content";
export default function BuildSteps() {
    return <section className="build" aria-labelledby="build-title"><h2 id="build-title">Build Steps</h2><p className="how-intro">These are the five steps the platform is built from.</p><ul className="how-list">{pipeline.map(({ step, fact }) => <li key={step}><strong>{step}</strong><span>{fact}</span></li>)}</ul></section>;
}
