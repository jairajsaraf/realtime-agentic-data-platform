"use client";
export default function ErrorPage({reset}: {reset: () => void}) {
  return <main id="content"><h1>The workspace could not display this response.</h1><button onClick={reset}>Try again</button></main>;
}
