/**
 * Console stands for the root routes, which the shell frames and gates by path; there is no
 * Console UI under `/s/console/`. Its own address sends the user to `/`.
 */
import { Navigate } from '@tanstack/react-router';

export default function ConsoleSpace() {
  return <Navigate to="/" replace />;
}
