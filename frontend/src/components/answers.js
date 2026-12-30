/** An answer without its recommendation to investigate further, which is shown as a card instead (Further.jsx). Nothing else is left out. */
export const withoutFurther = ({ response, further }) =>
  further ? `${response.slice(0, further.start).trimEnd()}\n\n${response.slice(further.end ?? response.length).trimStart()}`.trimEnd() : response;
