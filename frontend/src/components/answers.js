/** An answer without its closing recommendation to investigate further, which is shown as a card instead (Further.jsx). */
export const withoutFurther = (reply) => (reply.further ? reply.response.slice(0, reply.further.start).trimEnd() : reply.response);
