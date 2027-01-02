import ReactMarkdown, { type Components } from 'react-markdown'

// Reports are model output that can quote untrusted logs and API responses, so only a
// small, inert subset of Markdown renders. react-markdown builds React elements and never
// injects HTML: raw HTML in the text stays visible as text. Links render as their text
// only, as in Slack, so a URL quoted from a log is never clickable. Images are dropped.
const allowedElements = [
  'p', 'h1', 'h2', 'h3', 'h4', 'h5', 'h6', 'ul', 'ol', 'li', 'strong', 'em', 'code', 'pre', 'blockquote', 'hr', 'br', 'a',
]

// The page already has section headings such as "What happened", so the model's own
// headings sit one or two levels below them.
const components: Components = {
  h1: ({ children }) => <h3>{children}</h3>,
  h2: ({ children }) => <h3>{children}</h3>,
  h3: ({ children }) => <h4>{children}</h4>,
  h4: ({ children }) => <h5>{children}</h5>,
  h5: ({ children }) => <h5>{children}</h5>,
  h6: ({ children }) => <h5>{children}</h5>,
  a: ({ children }) => <span className="link-text">{children}</span>,
}

export function Markdown({ text }: { text: string }) {
  return (
    <div className="markdown">
      <ReactMarkdown allowedElements={allowedElements} unwrapDisallowed components={components}>
        {text}
      </ReactMarkdown>
    </div>
  )
}
