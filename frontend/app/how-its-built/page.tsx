import type { Metadata } from "next";
import BuildSteps from "../../components/BuildSteps";
import { platformFacts } from "../../lib/site-content";
export const metadata: Metadata = { title: "How It's Built" };
const repo = "https://github.com/jairajsaraf/realtime-agentic-data-platform";
export default function Page() {
    return <main id="content" tabIndex={-1} className="how"><div className="how-sheet">
        <h1>How It's Built</h1>
        <BuildSteps/>
        <section aria-labelledby="facts-title"><h2 id="facts-title">Platform Facts</h2>
            <p className="how-intro">These are the main parts of the platform and what each one does.</p>
            <ul className="how-list">{platformFacts.map(({ title, text }) => <li key={title}><strong>{title}</strong><p>{text}</p></li>)}</ul>
        </section>
        <p className="how-links"><a href={`${repo}#readme`}>Read the README on GitHub</a> <a href={`${repo}/tree/main/docs/adr`}>Read the design decisions on GitHub</a></p>
    </div></main>;
}
