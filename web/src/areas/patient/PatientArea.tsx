import { TEXT } from '../../text/en';

/** The patient's pages (link → code → order). Built in tasks A20/A21; this is the lazy chunk's shell. */
export default function PatientArea() {
  return <main id="main"><h1>{TEXT.patient.title}</h1></main>;
}
