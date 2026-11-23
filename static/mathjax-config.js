// MathJax configuration (must load before the MathJax script).
window.MathJax = {
  loader: { load: ['ui/safe'] },          // filter \href, \class, \style etc.
  tex: {
    inlineMath: [['\\(', '\\)']],         // never treat "$" in plain text as math
    displayMath: [['\\[', '\\]']],
    processEscapes: false,
  },
  options: {
    enableMenu: false,
  },
  output: {
    displayOverflow: 'linebreak',          // long equations wrap instead of overflowing
    linebreaks: { inline: true },
  },
  startup: { typeset: false },             // app.js typesets after inserting content
};
