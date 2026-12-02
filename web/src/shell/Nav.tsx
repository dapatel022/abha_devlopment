import { NavLink } from 'react-router';
import { navFor, type Role } from '../auth/roles';
import { TEXT } from '../text/en';

export function Nav({ role }: { role: Role }) {
  return (
    <nav aria-label={TEXT.shell.mainMenu} className="nav">
      <ul>
        {navFor(role).map((item) => (
          <li key={item.to}><NavLink to={item.to} end>{item.label}</NavLink></li>
        ))}
      </ul>
    </nav>
  );
}
